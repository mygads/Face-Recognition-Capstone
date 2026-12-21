<script setup lang="ts">
import UiDataTable from '../components/ui/UiDataTable.vue'
import UiRowAction from '../components/ui/UiRowAction.vue'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  ApiError,
  confirmEnrollmentCaptures,
  listClasses,
  listClassEnrollmentStatus,
  listFaceTemplates,
  reviewEnrollmentCaptures,
  revokeFaceTemplate,
  type EnrollmentCaptureResult,
  type EnrollmentCaptureReview,
  type EnrollmentStudentStatus,
  type FaceTemplate,
  type SchoolClass,
} from '../api/client'
import {
  UiAvatar,
  UiBadge,
  UiButton,
  UiCard,
  UiEmptyState,
  UiModal,
  UiPageHeader,
  UiSearchInput,
  UiSelect,
  UiStat,
  UiTextarea,
} from '../components/ui'
import FaceOverlay from '../components/FaceOverlay.vue'
import { useFaceLandmarks } from '../composables/useFaceLandmarks'
import { associateFaceRoles } from '../utils/faceLandmarks'
import { getCaptureCapabilities, type CaptureCapabilities } from '../api/browserCapture'
import {
  previewChecks,
  sampleFacePixels,
  type PreviewCheck,
  type PreviewSample,
} from '../utils/enrollmentPreviewQuality'
import { useAuthStore } from '../stores/auth'
import {
  fetchWithPreviewTimeout,
  previewBlob,
  previewJson,
  type PreviewResult,
} from '../utils/previewFetch'

type CapturePhase =
  | 'ready'
  | 'countdown'
  | 'capturing'
  | 'checking'
  | 'review'
  | 'confirming'
  | 'verify'
  | 'saved'
  | 'complete'
class EnrollmentCaptureError extends Error {}
type CapturedEnrollmentFrame = { image: Blob; agentSequence: number | null }
const agentFrameSequenceHeader = 'X-Presensi-Frame-Sequence'
type CameraFaceObservation = {
  x: number
  y: number
  width: number
  height: number
  landmarks?: number[][] | null
  role?: 'primary' | 'background' | 'ambiguous' | null
  is_primary?: boolean
  acceptable?: boolean
  reason_codes?: string[]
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
type LocalPreviewStatus = {
  camera_open: boolean
  recognition_state?: string
  camera_observation?: CameraObservation
}

const auth = useAuthStore()
const classes = ref<SchoolClass[]>([])
const students = ref<EnrollmentStudentStatus[]>([])
const selectedClassId = ref('')
const selectedStudentId = ref('')
const rosterSearch = ref('')
const filteredStudents = computed(() => {
  const q = rosterSearch.value.trim().toLowerCase()
  if (!q) return students.value
  return students.value.filter(
    (student) =>
      student.full_name.toLowerCase().includes(q) ||
      student.student_number.toLowerCase().includes(q),
  )
})
const enrolledCount = computed(
  () => students.value.filter((s) => s.template_status === 'enrolled').length,
)
const pendingCount = computed(
  () => students.value.filter((s) => s.template_status !== 'enrolled').length,
)
const capturePoseSteps = [
  { label: 'Lihat lurus ke kamera', guidance: 'Wajah menghadap kamera dengan posisi santai.' },
  {
    label: 'Putar sedikit ke kiri',
    guidance: 'Gerakkan kepala sedikit saja, jangan sampai keluar frame.',
  },
  {
    label: 'Putar sedikit ke kanan',
    guidance: 'Gerakkan kepala sedikit saja, jangan sampai keluar frame.',
  },
  { label: 'Kembali menghadap lurus', guidance: 'Lihat kamera seperti pada foto pertama.' },
] as const
const videoElement = ref<HTMLVideoElement | null>(null)
const labImageElement = ref<HTMLImageElement | null>(null)
const isLocalAIEdgeHost = ['localhost', '127.0.0.1'].includes(window.location.hostname)
const cameraSource = ref<'device' | 'lab'>('device')
const deploymentProfile = ref<CaptureCapabilities['deployment_profile'] | null>(null)
const profileLoading = ref(true)
let profileGeneration = 0
const canUseLabCamera = computed(() => deploymentProfile.value === 'AI_EDGE' && isLocalAIEdgeHost)
const profileLabel = computed(() => {
  switch (deploymentProfile.value) {
    case 'AI_WEB_CENTRAL':
      return 'AI Web Central'
    case 'AI_CENTRAL':
      return 'AI Central / STB'
    case 'AI_EDGE':
      return 'AI Edge'
    default:
      return profileLoading.value ? 'Memeriksa profil AI...' : 'Profil AI belum terverifikasi'
  }
})
const labStreamKey = ref(0)
const labStreamFailed = ref(false)
const localPreviewToken = ref<string | null>(null)
const cameraObservation = ref<CameraObservation | null>(null)
const localPreviewRecognitionState = ref<string | null>(null)
const localPreviewError = ref<string | null>(null)
const isOpeningLocalPreview = ref(false)
const devicePreviewError = ref<string | null>(null)
const devicePreviewRetry = ref<symbol | null>(null)
const deviceCameraGuidance = ref<HTMLElement | null>(null)
const isOpeningDevicePreview = ref(false)
const deviceFrameReady = ref(false)
const deviceAspect = ref<number | null>(null)
const deviceTrackMuted = ref(false)
const secureDeviceOrigin = window.isSecureContext
const previewHost = isLocalAIEdgeHost ? window.location.hostname : null
const previewBaseUrl = previewHost ? `http://${previewHost}:8765` : null
const labStreamSrc = computed(() => {
  if (!previewBaseUrl || !localPreviewToken.value) return null
  return `${previewBaseUrl}/v1/stream?token=${encodeURIComponent(localPreviewToken.value)}&retry=${labStreamKey.value}`
})
const capturePhase = ref<CapturePhase>('ready')
const countdownValue = ref(3)
const captureIndex = ref(0)
const captureResult = ref<EnrollmentCaptureResult | null>(null)
// Captured bytes and the review token stay in this component, never in
// persistent browser storage, object URLs, analytics, or the shared store.
let reviewedCaptures: readonly Blob[] | null = null
let reviewAbort: AbortController | null = null
let verificationAbort: AbortController | null = null
let activeTemplatesAbort: AbortController | null = null
let templateRetryTimer: number | undefined
const templateWait = ref(0)
let confirmationTimer: number | undefined
const confirmationWait = ref(0)
let reviewIdleTimer: number | undefined
let reviewRetentionElapsed = false
const captureReview = ref<EnrollmentCaptureReview | null>(null)
const confirmationUncertain = ref(false)
const isVerifyingEnrollment = ref(false)
const enrollmentVerification = ref<'active' | 'not_active' | 'student_missing' | null>(null)
const verifyExistingEnrollment = ref(false)
const reviewPanel = ref<HTMLElement | null>(null)
const identityCheckbox = ref<HTMLInputElement | null>(null)
const captureErrorElement = ref<HTMLElement | null>(null)
const captureError = ref<string | null>(null)
const duplicateWarnings = computed(
  () => (captureReview.value ?? captureResult.value)?.duplicate_warnings ?? [],
)
const activeTemplates = ref<FaceTemplate[]>([])
const isLoadingTemplates = ref(false)
const activeTemplatesLoadError = ref<string | null>(null)
const isRevoking = ref(false)
const pendingRevokeRefresh = ref<{
  classId: string
  studentId: string
  studentName: string
  acknowledgedBatches: string[]
  allAlreadyRevoked: boolean
} | null>(null)
const showRevokeConfirm = ref(false)
const revokeReason = ref('')
const identityConfirmed = ref(false)
const additionalFor = ref('')
const addingReference = computed(
  () =>
    !!selectedStudentId.value &&
    selectedStudentId.value === additionalFor.value &&
    selectedStudent.value?.template_status === 'enrolled',
)
const canAddReference = computed(
  () => new Set(activeTemplates.value.map((item) => item.enrollment_batch_id)).size === 1,
)
watch(
  selectedStudentId,
  () => {
    additionalFor.value = ''
  },
  { flush: 'sync' },
)
function toggleAdditional() {
  additionalFor.value = addingReference.value ? '' : selectedStudentId.value
  resetCapture()
}
const pageError = ref<string | null>(null)
const pageMessage = ref<string | null>(null)
const isLoadingClasses = ref(false)
const isLoadingRoster = ref(false)
const isLoading = computed(() => isLoadingClasses.value || isLoadingRoster.value)
const rosterLoadFailed = ref(false)
const classSelectionLost = ref(false)
const isStarting = ref(false)
const isSelectionLocked = computed(
  () =>
    isStarting.value ||
    captureReview.value !== null ||
    capturePhase.value === 'verify' ||
    isRevoking.value,
)
const canSelectLabCamera = computed(
  () => canUseLabCamera.value && !!previewBaseUrl && !isSelectionLocked.value,
)
const stream = ref<MediaStream | null>(null)
const selectedStudent = computed(
  () => students.value.find((student) => student.id === selectedStudentId.value) ?? null,
)
const showCaptureCamera = computed(
  () =>
    (addingReference.value ||
      cameraSource.value === 'lab' ||
      selectedStudent.value?.template_status !== 'enrolled') &&
    (capturePhase.value === 'ready' ||
      capturePhase.value === 'countdown' ||
      capturePhase.value === 'capturing'),
)
const nextEnrollmentStudent = computed(() => {
  const currentIndex = students.value.findIndex((student) => student.id === selectedStudentId.value)
  return (
    students.value
      .slice(currentIndex + 1)
      .find((student) => student.template_status !== 'enrolled') ?? null
  )
})
const capturePoseStep = computed(() =>
  addingReference.value
    ? {
        label: 'Tatap lensa kamera kedua',
        guidance: 'Jaga wajah tetap di tengah dan sejajar dengan kamera. Tidak perlu menoleh.',
      }
    : (capturePoseSteps[captureIndex.value - 1] ?? null),
)
const deviceFaceMesh = useFaceLandmarks(
  videoElement,
  computed(() => cameraSource.value === 'device' && stream.value !== null),
)
const labFaceMesh = useFaceLandmarks(
  labImageElement,
  computed(
    () =>
      cameraSource.value === 'lab' &&
      selectedStudent.value !== null &&
      Boolean(labStreamSrc.value) &&
      !labStreamFailed.value &&
      !localPreviewError.value,
  ),
)
const labFaceOverlays = computed(() =>
  associateFaceRoles(labFaceMesh.faces.value, cameraObservation.value?.faces ?? []),
)
const canRetryFaceMesh = computed(() =>
  cameraSource.value === 'device'
    ? deviceFrameReady.value &&
      !deviceTrackMuted.value &&
      deviceFaceMesh.state.value === 'unavailable'
    : !!labImageElement.value &&
      !labStreamFailed.value &&
      !localPreviewError.value &&
      labFaceMesh.state.value === 'unavailable',
)

function retryFaceMesh(): void {
  if (!canRetryFaceMesh.value) return
  if (cameraSource.value === 'device') deviceFaceMesh.retry()
  else labFaceMesh.retry()
}
let flowVersion = 0
let devicePermissionPending = false
let resumeAfterDevicePermission = false
let previewGeneration = 0
let statusTimer: number | undefined
let streamRetryTimer: number | undefined
let streamRetryAttempts = 0
const MAX_STREAM_RETRY_DELAY_MS = 8000

const cameraObservationLabel = computed(() => {
  if (cameraSource.value === 'lab' && localPreviewRecognitionState.value === 'camera_disabled') {
    return 'Kamera dijeda'
  }
  switch (cameraObservation.value?.state) {
    case 'ready':
      return 'Wajah siap ditangkap'
    case 'adjust':
      return 'Atur posisi atau pencahayaan'
    case 'no_face':
      return 'Mencari wajah'
    case 'multiple_faces':
      return 'Pastikan satu orang di dalam frame'
    case 'unavailable':
      return 'Pemeriksaan wajah tidak tersedia'
    default:
      return 'Menyiapkan deteksi wajah AI_EDGE'
  }
})
const cameraObservationMessage = computed(
  () =>
    localPreviewError.value ??
    cameraObservation.value?.message ??
    'Menunggu hasil deteksi wajah dari AI_EDGE…',
)
const qualityChecks = ref<PreviewCheck[]>([])
let previousPreviewSample: PreviewSample | null = null
let lastPreviewCheckAt = -Infinity
function clearPreviewChecks(): void {
  qualityChecks.value = []
  previousPreviewSample = null
  lastPreviewCheckAt = -Infinity
}
watch(
  [deviceFaceMesh.faces, deviceFrameReady, deviceTrackMuted, cameraSource],
  () => {
    const video = videoElement.value
    const faces = deviceFaceMesh.faces.value
    if (
      cameraSource.value !== 'device' ||
      !deviceFrameReady.value ||
      deviceTrackMuted.value ||
      !video ||
      faces.length !== 1
    ) {
      clearPreviewChecks()
      return
    }
    const now = performance.now()
    if (now - lastPreviewCheckAt < 500) return
    lastPreviewCheckAt = now
    const face = faces[0]
    const box = { x: face.x, y: face.y, width: face.width, height: face.height }
    qualityChecks.value = previewChecks(
      box,
      video.videoWidth,
      video.videoHeight,
      sampleFacePixels(video, box),
      previousPreviewSample,
      now,
    )
    previousPreviewSample = { box, at: now }
  },
  { flush: 'post' },
)
const deviceCameraGuidanceLabel = computed(() => {
  if (devicePreviewRetry.value) return 'Membuka ulang preview...'
  if (deviceTrackMuted.value) return 'Kamera perangkat terhenti'
  if (devicePreviewError.value) return 'Kamera perangkat belum siap'
  if (deviceFaceMesh.state.value === 'loading') return 'Menyiapkan deteksi wajah...'
  if (deviceFaceMesh.state.value === 'unavailable') return 'Panduan otomatis tidak tersedia'
  if (deviceFaceMesh.state.value === 'ready') {
    if (deviceFaceMesh.faces.value.length > 1) return 'Pastikan hanya satu wajah'
    if (deviceFaceMesh.faces.value.length === 1)
      return qualityChecks.value.some((check) => check.tone === 'adjust')
        ? 'Wajah terdeteksi - perlu penyesuaian'
        : 'Wajah terdeteksi'
    return 'Mencari wajah'
  }
  return stream.value ? 'Menghubungkan deteksi wajah...' : 'Kamera perangkat belum aktif'
})
const deviceCameraGuidanceMessage = computed(() => {
  if (devicePreviewRetry.value)
    return 'Jika browser meminta izin kamera, izinkan untuk melanjutkan.'
  if (devicePreviewError.value) return devicePreviewError.value
  if (deviceTrackMuted.value) return 'Tunggu hingga preview kembali bergerak.'
  if (deviceFaceMesh.state.value === 'loading')
    return 'Tunggu sebentar. Posisikan wajah di tengah dengan cahaya dari depan.'
  if (deviceFaceMesh.state.value === 'ready') {
    if (deviceFaceMesh.faces.value.length > 1)
      return 'Minta orang lain menjauh dari kamera sebelum mengambil foto.'
    if (deviceFaceMesh.faces.value.length === 1)
      return (
        qualityChecks.value.find((check) => check.tone === 'adjust')?.label ??
        'Tahan posisi sejenak saat foto diambil. Server akan memeriksa hasilnya.'
      )
    return 'Posisikan satu wajah di depan kamera dengan pencahayaan yang cukup.'
  }
  if (deviceFaceMesh.state.value === 'unavailable')
    return 'Video kamera tetap berjalan. Atur cahaya, fokus, dan posisi secara manual, atau muat ulang panduan.'
  return 'Kamera diproses di browser. Server memeriksa setiap foto.'
})
const labMeshStatus = computed(() => {
  if (localPreviewRecognitionState.value === 'camera_disabled')
    return 'Lanjutkan kamera untuk mengambil foto.'
  if (localPreviewError.value) return localPreviewError.value
  if (!labStreamSrc.value || labStreamFailed.value) return 'Menunggu gambar dari kamera lab.'
  if (labFaceMesh.state.value === 'unavailable')
    return 'Panduan visual belum tersedia. Ikuti pemeriksaan kualitas kamera lab.'
  return cameraObservation.value?.state === 'ready'
    ? 'Tahan posisi sejenak saat setiap foto diambil.'
    : 'Pastikan satu wajah terlihat jelas, cukup terang, dan tidak terpotong.'
})
const deviceCameraGuidanceTone = computed(() => {
  if (deviceTrackMuted.value) return 'unavailable'
  if (devicePreviewError.value || deviceFaceMesh.state.value === 'unavailable') return 'unavailable'
  if (deviceFaceMesh.faces.value.length > 1) return 'multiple_faces'
  if (deviceFaceMesh.faces.value.length === 1)
    return qualityChecks.value.some((check) => check.tone === 'adjust') ? 'adjust' : 'ready'
  if (deviceFaceMesh.state.value === 'ready') return 'no_face'
  return deviceFaceMesh.state.value
})
const canStartCapture = computed(() =>
  cameraSource.value === 'device'
    ? deviceFrameReady.value && !isOpeningDevicePreview.value
    : Boolean(
        localPreviewToken.value &&
        cameraObservation.value?.state === 'ready' &&
        !labStreamFailed.value,
      ),
)
const eligibleStudents = computed(() =>
  students.value.filter((student) => student.template_status !== 'enrolled'),
)
const progressPercent = computed<number | null>(() => {
  if (capturePhase.value === 'countdown') return 5
  if (capturePhase.value === 'capturing') return Math.round((captureIndex.value / 4) * 70) + 10
  if (capturePhase.value === 'saved') return 100
  if (capturePhase.value === 'checking' || capturePhase.value === 'confirming') return null
  return 0
})

function formatError(error: unknown): string {
  if (error instanceof EnrollmentCaptureError) return error.message
  if (error instanceof ApiError) {
    const details = error.details?.map((item) => `${item.field}: ${item.message}`)
    return details?.length ? details.join(' · ') : error.message
  }
  if (error instanceof DOMException && error.name === 'NotAllowedError') {
    return 'Akses kamera belum diizinkan. Izinkan kamera pada browser lalu coba lagi.'
  }
  return 'Permintaan tidak dapat diproses. Periksa kamera dan koneksi, lalu coba lagi.'
}

function formatReviewError(error: unknown): string {
  if (!(error instanceof ApiError)) return formatError(error)
  if (error.code === 'enrollment_models_unavailable') {
    return 'Pemeriksaan wajah belum tersedia di server. Hubungi administrator untuk memeriksa konfigurasi model enrollment.'
  }
  if (!['insufficient_distinct_captures', 'insufficient_quality_captures'].includes(error.code))
    return formatError(error)
  const details = (error.details ?? [])
    .filter((item) => /^Foto [1-9][0-9]?$/.test(item.field) && typeof item.message === 'string')
    .slice(0, 30)
    .map((item) => item.field + ': ' + item.message)
  return [
    error.message,
    ...details,
    details.length
      ? 'Perbaiki sesuai petunjuk di atas, lalu ambil ulang. Belum ada acuan wajah yang disimpan.'
      : error.code === 'insufficient_distinct_captures'
        ? 'Belum ada acuan wajah yang disimpan. Pastikan gambar preview bergerak, lalu ambil ulang dengan posisi stabil.'
        : 'Belum ada acuan wajah yang disimpan. Pastikan satu wajah, cahaya dari depan, dan posisi stabil saat foto diambil.',
  ].join('\n')
}

function delay(milliseconds: number): Promise<void> {
  return new Promise((resolve) => window.setTimeout(resolve, milliseconds))
}

function isDeviceTrackUsable(track: MediaStreamTrack): boolean {
  return track.readyState === 'live' && track.enabled && !track.muted
}

function hasDeviceFrame(): boolean {
  const video = videoElement.value
  return Boolean(
    stream.value?.getVideoTracks().some(isDeviceTrackUsable) &&
    video &&
    video.srcObject === stream.value &&
    video.readyState >= HTMLMediaElement.HAVE_CURRENT_DATA &&
    video.videoWidth > 0 &&
    video.videoHeight > 0,
  )
}

function refreshDeviceFrame(): void {
  const video = videoElement.value
  if (video?.videoWidth && video.videoHeight)
    deviceAspect.value = video.videoWidth / video.videoHeight
  deviceFrameReady.value = hasDeviceFrame()
}

function resetDeviceFrame(): void {
  deviceFrameReady.value = false
}

function stopCamera(): void {
  deviceAspect.value = null
  resumeAfterDevicePermission = false
  const current = stream.value
  stream.value = null
  isOpeningDevicePreview.value = false
  devicePreviewRetry.value = null
  deviceTrackMuted.value = false
  resetDeviceFrame()
  clearPreviewChecks()
  current?.getTracks().forEach((track) => track.stop())
  if (videoElement.value) videoElement.value.srcObject = null
}

function interruptDeviceCapture(): void {
  resetDeviceFrame()
  interruptCameraCapture()
}

function interruptCameraCapture(): void {
  identityConfirmed.value = false
  if (capturePhase.value !== 'countdown' && capturePhase.value !== 'capturing') return
  flowVersion += 1
  isStarting.value = false
  capturePhase.value = 'ready'
  captureIndex.value = 0
  pageMessage.value =
    'Pengambilan dibatalkan karena kamera terhenti. Periksa identitas sebelum mengambil ulang.'
}

function handleLabStreamLoad(): void {
  if (streamRetryTimer) window.clearTimeout(streamRetryTimer)
  streamRetryTimer = undefined
  streamRetryAttempts = 0
  labStreamFailed.value = false
  localPreviewError.value = null
}

async function startDevicePreview(): Promise<void> {
  if (
    cameraSource.value !== 'device' ||
    document.hidden ||
    !selectedStudent.value ||
    !showCaptureCamera.value ||
    !videoElement.value ||
    stream.value ||
    isOpeningDevicePreview.value
  )
    return
  // getUserMedia cannot be aborted. A foreground resume must not open
  // a second permission request while the invalidated request is pending.
  if (devicePermissionPending) {
    resumeAfterDevicePermission = true
    return
  }
  if (!secureDeviceOrigin) {
    devicePreviewError.value =
      'Di HP, buka alamat HTTPS yang valid. Alamat HTTP di Wi-Fi tidak bisa membuka kamera.'
    return
  }
  if (!navigator.mediaDevices?.getUserMedia) {
    devicePreviewError.value = 'Browser ini tidak dapat membuka kamera. Periksa izin dan perangkat.'
    return
  }
  const currentFlow = ++flowVersion
  devicePreviewError.value = null
  isOpeningDevicePreview.value = true
  let resumeAfterSettlement = false
  try {
    let cameraStream: MediaStream
    devicePermissionPending = true
    try {
      cameraStream = await navigator.mediaDevices.getUserMedia({
        audio: false,
        video: {
          facingMode: 'user',
          width: { ideal: 640 },
          height: { ideal: 480 },
          aspectRatio: { ideal: 4 / 3 },
        },
      })
    } finally {
      devicePermissionPending = false
      resumeAfterSettlement = resumeAfterDevicePermission
      resumeAfterDevicePermission = false
    }
    if (currentFlow !== flowVersion || document.hidden) {
      cameraStream.getTracks().forEach((track) => track.stop())
      return
    }
    stream.value = cameraStream
    const videoTracks = cameraStream.getVideoTracks()
    deviceTrackMuted.value = !videoTracks.some(isDeviceTrackUsable)
    for (const track of videoTracks) {
      track.addEventListener?.('mute', () => {
        if (stream.value !== cameraStream) return
        deviceTrackMuted.value = !videoTracks.some(isDeviceTrackUsable)
        if (deviceTrackMuted.value) interruptDeviceCapture()
      })
      track.addEventListener?.('unmute', () => {
        if (stream.value !== cameraStream) return
        deviceTrackMuted.value = !videoTracks.some(isDeviceTrackUsable)
        refreshDeviceFrame()
      })
      track.addEventListener?.(
        'ended',
        () => {
          if (stream.value !== cameraStream) return
          stopCamera()
          interruptDeviceCapture()
          devicePreviewError.value =
            'Kamera perangkat terputus. Muat ulang preview untuk melanjutkan.'
        },
        { once: true },
      )
    }
    if (!videoElement.value) throw new Error('Preview kamera tidak tersedia.')
    videoElement.value.srcObject = stream.value
    await videoElement.value.play()
    if (currentFlow === flowVersion) refreshDeviceFrame()
  } catch (error) {
    if (currentFlow !== flowVersion) return
    stopCamera()
    if (error instanceof DOMException && error.name === 'NotAllowedError') {
      devicePreviewError.value =
        'Akses kamera belum diizinkan. Izinkan kamera pada browser lalu muat ulang preview.'
    } else if (error instanceof DOMException && error.name === 'NotReadableError') {
      devicePreviewError.value =
        'Kamera sedang dipakai aplikasi lain. Tutup aplikasi atau tab yang memakai kamera, lalu muat ulang preview.' +
        (canSelectLabCamera.value ? ' Jika ini kamera lab, pilih Kamera lab via AI_EDGE.' : '')
    } else {
      devicePreviewError.value = 'Preview kamera tidak dapat dibuka. Periksa kamera lalu coba lagi.'
    }
  } finally {
    if (currentFlow === flowVersion) isOpeningDevicePreview.value = false
    else if (resumeAfterSettlement) void startDevicePreview()
  }
}

async function retryDevicePreview(event: MouseEvent): Promise<void> {
  if (!devicePreviewError.value || isOpeningDevicePreview.value || devicePreviewRetry.value) return
  const button = event.currentTarget
  const attempt = Symbol()
  devicePreviewRetry.value = attempt
  try {
    await startDevicePreview()
  } finally {
    if (devicePreviewRetry.value === attempt) {
      if (!devicePreviewError.value && document.activeElement === button) {
        deviceCameraGuidance.value?.focus({ preventScroll: true })
      }
      devicePreviewRetry.value = null
    }
  }
}

async function openLocalPreviewSession(): Promise<string> {
  if (!canUseLabCamera.value || !previewBaseUrl) {
    throw new Error('Preview AI_EDGE hanya tersedia di komputer lab yang menjalankan agent.')
  }
  const accessToken = auth.getValidAccessToken()
  if (!accessToken)
    throw new Error('Sesi login berakhir. Masuk kembali lalu buka pendaftaran wajah.')
  const response = await fetchWithPreviewTimeout(
    `${previewBaseUrl}/v1/session`,
    {
      method: 'POST',
      headers: { Authorization: `Bearer ${accessToken}` },
      cache: 'no-store',
    },
    previewJson,
  )
  if (!response.ok) {
    if (response.status === 403) {
      throw new Error('Preview AI_EDGE hanya tersedia untuk Admin atau Laboran.')
    }
    throw new Error(
      'Agent AI_EDGE tidak merespons. Pastikan service kamera berjalan di komputer ini.',
    )
  }
  const result = response.data as { preview_token?: unknown }
  if (typeof result.preview_token !== 'string') {
    throw new Error('Agent AI_EDGE mengirim token preview yang tidak valid.')
  }
  return result.preview_token
}

async function closeLocalPreviewSession(token: string): Promise<void> {
  if (!previewBaseUrl) return
  await fetch(`${previewBaseUrl}/v1/session`, {
    method: 'DELETE',
    headers: { 'X-Presensi-Preview-Token': token },
    cache: 'no-store',
    keepalive: true,
  }).catch(() => undefined)
}

function stopLocalPreview(): void {
  previewGeneration += 1
  isOpeningLocalPreview.value = false
  if (statusTimer) window.clearTimeout(statusTimer)
  if (streamRetryTimer) window.clearTimeout(streamRetryTimer)
  statusTimer = undefined
  streamRetryTimer = undefined
  streamRetryAttempts = 0
  const token = localPreviewToken.value
  localPreviewToken.value = null
  cameraObservation.value = null
  localPreviewRecognitionState.value = null
  localPreviewError.value = null
  if (token) void closeLocalPreviewSession(token)
}

function resumeCameraPreview(): void {
  if (profileLoading.value) return
  if (!canUseLabCamera.value && cameraSource.value === 'lab') cameraSource.value = 'device'
  if (cameraSource.value === 'device') void nextTick().then(startDevicePreview)
  else void startLocalPreview()
}

async function fetchLocalPreview<T>(
  path: '/v1/status' | '/v1/frame.jpg',
  read: (response: Response) => Promise<T>,
  onRequest?: (lease: string) => void,
): Promise<PreviewResult<T>> {
  if (!previewBaseUrl || !localPreviewToken.value) {
    throw new Error('Sesi preview AI_EDGE belum aktif.')
  }
  const requestToken = localPreviewToken.value
  onRequest?.(requestToken)
  let response = await fetchWithPreviewTimeout(
    `${previewBaseUrl}${path}`,
    {
      headers: { 'X-Presensi-Preview-Token': requestToken },
      cache: 'no-store',
    },
    read,
  )
  if (
    response.status === 401 &&
    localPreviewToken.value === requestToken &&
    cameraSource.value === 'lab'
  ) {
    const nextToken = await openLocalPreviewSession()
    if (localPreviewToken.value !== requestToken || cameraSource.value !== 'lab') {
      void closeLocalPreviewSession(nextToken)
      throw new Error('Sesi preview AI_EDGE telah ditutup.')
    }
    localPreviewToken.value = nextToken
    void closeLocalPreviewSession(requestToken)
    labStreamKey.value += 1
    labStreamFailed.value = false
    localPreviewError.value = null
    onRequest?.(nextToken)
    response = await fetchWithPreviewTimeout(
      `${previewBaseUrl}${path}`,
      {
        headers: { 'X-Presensi-Preview-Token': localPreviewToken.value },
        cache: 'no-store',
      },
      read,
    )
  }
  return response
}

async function pollLocalPreviewStatus(generation: number): Promise<void> {
  if (generation !== previewGeneration || cameraSource.value !== 'lab' || !selectedStudent.value) {
    return
  }
  let requestLease = localPreviewToken.value
  const isCurrent = () =>
    generation === previewGeneration && requestLease === localPreviewToken.value
  try {
    const response = await fetchLocalPreview('/v1/status', previewJson, (lease) => {
      requestLease = lease
    })
    if (!response.ok) throw new Error('Status kamera AI_EDGE belum tersedia.')
    const status = response.data as LocalPreviewStatus
    if (isCurrent()) {
      localPreviewRecognitionState.value = status.recognition_state ?? null
      if (
        !status.camera_open &&
        status.recognition_state === 'camera_disabled' &&
        (capturePhase.value === 'countdown' || capturePhase.value === 'capturing')
      ) {
        interruptCameraCapture()
      }
      cameraObservation.value = status.camera_open ? (status.camera_observation ?? null) : null
      localPreviewError.value = status.camera_open
        ? null
        : status.recognition_state === 'camera_disabled'
          ? 'Kamera dijeda dari halaman Perangkat. Lanjutkan kamera untuk menampilkan preview.'
          : 'Agent belum membuka kamera. Periksa kamera dan service AI_EDGE.'
    }
  } catch (error) {
    if (isCurrent()) {
      localPreviewRecognitionState.value = null
      cameraObservation.value = null
      localPreviewError.value =
        error instanceof Error ? error.message : 'Status deteksi AI_EDGE tidak tersedia.'
    }
  } finally {
    if (generation === previewGeneration && cameraSource.value === 'lab') {
      statusTimer = window.setTimeout(() => void pollLocalPreviewStatus(generation), 500)
    }
  }
}

async function startLocalPreview(): Promise<void> {
  if (
    cameraSource.value !== 'lab' ||
    !selectedStudent.value ||
    !showCaptureCamera.value ||
    localPreviewToken.value ||
    isOpeningLocalPreview.value
  ) {
    return
  }
  if (!canUseLabCamera.value || !previewBaseUrl) {
    localPreviewError.value = 'Pilih kamera perangkat ini atau buka aplikasi di komputer AI Edge.'
    return
  }
  const generation = ++previewGeneration
  isOpeningLocalPreview.value = true
  localPreviewError.value = null
  labStreamFailed.value = false
  try {
    const token = await openLocalPreviewSession()
    if (generation !== previewGeneration || cameraSource.value !== 'lab') {
      void closeLocalPreviewSession(token)
      return
    }
    localPreviewToken.value = token
    labStreamKey.value += 1
    streamRetryAttempts = 0
    void pollLocalPreviewStatus(generation)
  } catch (error) {
    if (generation === previewGeneration) {
      localPreviewError.value =
        error instanceof Error ? error.message : 'Preview AI_EDGE tidak dapat dibuka.'
    }
  } finally {
    if (generation === previewGeneration) isOpeningLocalPreview.value = false
  }
}

function scheduleLabStreamRetry(): void {
  if (streamRetryTimer) return
  streamRetryAttempts += 1
  const exponent = Math.min(streamRetryAttempts - 1, 4)
  const delay = Math.min(500 * 2 ** exponent, MAX_STREAM_RETRY_DELAY_MS)
  streamRetryTimer = window.setTimeout(() => {
    streamRetryTimer = undefined
    void retryLabStream(true)
  }, delay)
}

async function retryLabStream(automatic = false): Promise<void> {
  if (streamRetryTimer) window.clearTimeout(streamRetryTimer)
  streamRetryTimer = undefined
  if (!automatic) streamRetryAttempts = 0
  if (cameraSource.value !== 'lab' || isOpeningLocalPreview.value) return
  if (!localPreviewToken.value) {
    void startLocalPreview()
    return
  }

  const generation = previewGeneration
  const previousToken = localPreviewToken.value
  isOpeningLocalPreview.value = true
  localPreviewError.value = null
  try {
    const nextToken = await openLocalPreviewSession()
    if (
      generation !== previewGeneration ||
      cameraSource.value !== 'lab' ||
      localPreviewToken.value !== previousToken
    ) {
      void closeLocalPreviewSession(nextToken)
      return
    }
    localPreviewToken.value = nextToken
    labStreamKey.value += 1
    labStreamFailed.value = false
    void closeLocalPreviewSession(previousToken)
  } catch (error) {
    if (generation === previewGeneration && cameraSource.value === 'lab') {
      localPreviewError.value =
        error instanceof Error ? error.message : 'Preview AI_EDGE tidak dapat dibuka.'
      labStreamFailed.value = true
      if (automatic) scheduleLabStreamRetry()
    }
  } finally {
    if (generation === previewGeneration) isOpeningLocalPreview.value = false
  }
}

function handleLabStreamError(): void {
  labStreamFailed.value = true
  cameraObservation.value = null
  scheduleLabStreamRetry()
}

let classLoadGeneration = 0
const ENROLLMENT_CLASS_PAGE_SIZE = 100

async function loadClasses(): Promise<void> {
  if (isLoading.value || isSelectionLocked.value) return
  const generation = ++classLoadGeneration
  isLoadingClasses.value = true
  pageError.value = null
  captureError.value = null
  try {
    const nextClasses = new Map<string, SchoolClass>()
    let offset = 0
    // Do not silently publish a partial selection on a failed later page.
    for (let page = 0; ; page += 1) {
      if (page >= 100) throw new Error('Daftar kelas terlalu besar untuk dimuat sekaligus.')
      const result = await listClasses({
        limit: ENROLLMENT_CLASS_PAGE_SIZE,
        offset,
        is_active: true,
      })
      if (generation !== classLoadGeneration) return
      for (const row of result.items) {
        if (nextClasses.has(row.id)) {
          throw new Error('Daftar kelas berubah saat dimuat. Sinkronkan data lagi.')
        }
        nextClasses.set(row.id, row)
      }
      offset += result.items.length
      const expectedTotal = result.pagination?.total ?? offset
      if (offset >= expectedTotal) break
      if (!result.items.length) {
        throw new Error('Daftar kelas berubah saat dimuat. Sinkronkan data lagi.')
      }
    }
    classes.value = [...nextClasses.values()]
    const currentClass = selectedClassId.value
    if (currentClass && !nextClasses.has(currentClass)) {
      classSelectionLost.value = true
    }
    const nextClass = nextClasses.has(currentClass)
      ? currentClass
      : classSelectionLost.value
        ? ''
        : (classes.value[0]?.id ?? '')
    if (currentClass === nextClass) {
      await loadRoster(nextClass)
    } else {
      selectedClassId.value = nextClass
    }
  } catch (error) {
    if (generation === classLoadGeneration) {
      pageError.value = 'Daftar kelas belum bisa disegarkan. ' + formatError(error)
    }
  } finally {
    if (generation === classLoadGeneration) isLoadingClasses.value = false
  }
}

let rosterLoadGeneration = 0
async function loadRoster(classId: string): Promise<void> {
  cancelVerificationRead()
  const generation = ++rosterLoadGeneration
  const isCurrentRoster = () =>
    generation === rosterLoadGeneration && selectedClassId.value === classId
  flowVersion += 1
  clearReview()
  stopCamera()
  stopLocalPreview()
  isStarting.value = false
  students.value = []
  clearActiveTemplateRead()
  pendingRevokeRefresh.value = null
  selectedStudentId.value = ''
  capturePhase.value = 'ready'
  captureResult.value = null
  identityConfirmed.value = false
  captureError.value = null
  pageMessage.value = null
  pageError.value = null
  rosterLoadFailed.value = false
  if (!classId) {
    isLoadingRoster.value = false
    return
  }

  isLoadingRoster.value = true
  try {
    const roster = await listClassEnrollmentStatus(classId)
    if (!isCurrentRoster()) return
    students.value = roster
    selectedStudentId.value = eligibleStudents.value[0]?.id ?? ''
  } catch (error) {
    if (isCurrentRoster()) {
      rosterLoadFailed.value = true
      pageError.value = 'Daftar siswa belum bisa dimuat. ' + formatError(error)
    }
  } finally {
    if (isCurrentRoster()) isLoadingRoster.value = false
  }
  if (!isCurrentRoster()) return
  resumeCameraPreview()
}

async function loadEnrollmentProfile(): Promise<void> {
  const generation = ++profileGeneration
  try {
    const capabilities = await getCaptureCapabilities()
    if (generation !== profileGeneration) return
    if (['AI_EDGE', 'AI_CENTRAL', 'AI_WEB_CENTRAL'].includes(capabilities.deployment_profile))
      deploymentProfile.value = capabilities.deployment_profile
  } catch {
    if (generation === profileGeneration) deploymentProfile.value = null
  } finally {
    if (generation === profileGeneration) {
      cameraSource.value = canUseLabCamera.value ? 'lab' : 'device'
      profileLoading.value = false
      void loadClasses()
    }
  }
}

onMounted(() => {
  document.addEventListener('visibilitychange', handleVisibilityChange)
  window.addEventListener('pagehide', handlePageHide)
  window.addEventListener('pageshow', handlePageShow)
  void loadEnrollmentProfile()
})

watch(cameraSource, (source) => {
  flowVersion += 1
  stopCamera()
  identityConfirmed.value = false
  captureError.value = null
  labStreamFailed.value = false
  if (source === 'device') {
    stopLocalPreview()
  }
  resumeCameraPreview()
})

watch(selectedClassId, (classId, previousClassId) => {
  if (classId === previousClassId) return
  if (classId) classSelectionLost.value = false
  void loadRoster(classId)
})

onBeforeUnmount(() => {
  profileGeneration += 1
  cancelVerificationRead()
  clearActiveTemplateRead()
  pendingRevokeRefresh.value = null
  document.removeEventListener('visibilitychange', handleVisibilityChange)
  window.removeEventListener('pagehide', handlePageHide)
  window.removeEventListener('pageshow', handlePageShow)
  classLoadGeneration += 1
  rosterLoadGeneration += 1
  flowVersion += 1
  clearReview()
  stopCamera()
  stopLocalPreview()
})

function handlePageHide(): void {
  // A BFCache restore must not resume a biometric draft. An ordinary exit
  // also needs best-effort Agent lease cleanup; Vue may never unmount it.
  suspendEnrollment()
}

function handleVisibilityChange(): void {
  // A phone may hide the document without navigating or unloading it.
  // Do not change the behavior of the dedicated AI Edge lab preview here.
  if (cameraSource.value !== 'device') return
  if (document.hidden) suspendEnrollment()
  else if (showCaptureCamera.value) resumeCameraPreview()
}

function suspendEnrollment(): void {
  const submitted = capturePhase.value === 'confirming' || confirmationUncertain.value
  const wasDraft = isStarting.value || captureReview.value !== null
  flowVersion += 1
  identityConfirmed.value = false
  cancelVerificationRead()
  clearReview()
  stopCamera()
  stopLocalPreview()
  if (submitted || wasDraft) {
    capturePhase.value = submitted ? 'verify' : 'ready'
    isStarting.value = false
    captureIndex.value = 0
    captureError.value = null
    pageMessage.value =
      wasDraft && !submitted
        ? 'Pengambilan dibatalkan karena halaman ditinggalkan. Periksa identitas sebelum mengambil ulang.'
        : null
    if (submitted) {
      verifyExistingEnrollment.value = false
      enrollmentVerification.value = null
    }
  }
}

function handlePageShow(event: PageTransitionEvent): void {
  if (!event.persisted || !showCaptureCamera.value) return
  resumeCameraPreview()
}

async function captureVideoFrame(): Promise<CapturedEnrollmentFrame> {
  if (cameraSource.value === 'lab') {
    let response: PreviewResult<Blob>
    try {
      response = await fetchLocalPreview('/v1/frame.jpg', previewBlob)
    } catch {
      throw new EnrollmentCaptureError(
        `Gambar ke-${captureIndex.value} tidak dapat diambil. Periksa koneksi ke AI_EDGE, lalu coba lagi.`,
      )
    }
    if (!response.ok) {
      throw new EnrollmentCaptureError(
        `Gambar ke-${captureIndex.value} dari kamera AI_EDGE belum tersedia. Tunggu hingga kamera siap, lalu ambil ulang.`,
      )
    }
    const header = response.headers.get(agentFrameSequenceHeader)
    const sequence = Number(header)
    if (!header || !/^[1-9]\d*$/.test(header) || !Number.isSafeInteger(sequence)) {
      throw new EnrollmentCaptureError(
        'Urutan gambar dari kamera AI_EDGE tidak dapat diperiksa. Perbarui agent dan coba lagi, atau pilih Kamera perangkat ini.',
      )
    }
    return { image: response.data, agentSequence: sequence }
  }

  const canvas = document.createElement('canvas')
  const video = videoElement.value
  if (!video || !deviceFrameReady.value || !hasDeviceFrame()) {
    throw new Error('Kamera belum siap.')
  }
  canvas.width = video.videoWidth
  canvas.height = video.videoHeight
  const context = canvas.getContext('2d')
  if (!context) throw new Error('Kamera belum siap.')
  context.drawImage(video, 0, 0, canvas.width, canvas.height)
  const image = await new Promise<Blob>((resolve, reject) => {
    canvas.toBlob(
      (image) => (image ? resolve(image) : reject(new Error('Capture kamera gagal.'))),
      'image/jpeg',
      0.88,
    )
  })
  return { image, agentSequence: null }
}

async function startEnrollment(): Promise<void> {
  const student = selectedStudent.value
  if (
    !student ||
    (student.template_status === 'enrolled' && !addingReference.value) ||
    isLoading.value ||
    isSelectionLocked.value ||
    capturePhase.value !== 'ready' ||
    (cameraSource.value === 'device' && document.hidden) ||
    !identityConfirmed.value
  )
    return
  captureError.value = null
  pageMessage.value = null
  captureResult.value = null
  captureIndex.value = 0
  isStarting.value = true
  const currentFlow = ++flowVersion
  const capturePreviewToken = cameraSource.value === 'lab' ? localPreviewToken.value : null

  try {
    if (cameraSource.value === 'lab') {
      // Single-owner: stream dan frame capture berasal dari agent yang sama
      // dengan deteksi YuNet; browser tidak membuka webcam kedua.
      stopCamera()
      if (!localPreviewToken.value || labStreamFailed.value) {
        throw new EnrollmentCaptureError(
          localPreviewError.value ?? 'Stream kamera lab belum tersedia.',
        )
      }
      if (cameraObservation.value?.state !== 'ready') {
        throw new EnrollmentCaptureError(
          cameraObservation.value?.message ??
            'Tunggu sampai deteksi AI_EDGE menemukan satu wajah siap.',
        )
      }
    } else if (!canStartCapture.value || !hasDeviceFrame()) {
      throw new EnrollmentCaptureError(
        devicePreviewError.value ?? 'Preview kamera belum siap. Tunggu sebentar.',
      )
    }
    capturePhase.value = 'countdown'
    for (let remaining = 3; remaining > 0; remaining -= 1) {
      countdownValue.value = remaining
      await delay(1000)
      if (currentFlow !== flowVersion) return
    }

    capturePhase.value = 'capturing'
    const captures: Blob[] = []
    let lastAgentSequence: number | null = null
    for (let index = 0; index < 4; index += 1) {
      captureIndex.value = index + 1
      // Show each prompt before its frame is captured so the student can
      // follow the small pose change without guessing when the shutter fires.
      await delay(index === 0 ? 600 : 1000)
      if (currentFlow !== flowVersion) return
      const frame = await captureVideoFrame()
      if (currentFlow !== flowVersion) return
      if (frame.agentSequence !== null) {
        if (
          localPreviewToken.value !== capturePreviewToken ||
          (lastAgentSequence !== null && frame.agentSequence <= lastAgentSequence)
        ) {
          throw new EnrollmentCaptureError(
            'Kamera AI_EDGE mengirim gambar berulang atau sesi kameranya berubah. Ulangi pengambilan sebelum mengirim.',
          )
        }
        lastAgentSequence = frame.agentSequence
      }
      captures.push(frame.image)
    }

    capturePhase.value = 'checking'
    stopCamera()
    stopLocalPreview()
    const abort = new AbortController()
    reviewAbort = abort
    const review = await reviewEnrollmentCaptures(
      student.id,
      captures,
      abort.signal,
      addingReference.value,
    )
    if (currentFlow !== flowVersion) return
    if (
      review.student_id !== student.id ||
      typeof review.review_token !== 'string' ||
      !review.review_token ||
      !Number.isFinite(Date.parse(review.expires_at))
    ) {
      throw new EnrollmentCaptureError('Hasil pemeriksaan tidak valid untuk siswa yang dipilih.')
    }
    reviewAbort = null
    reviewedCaptures = captures
    captureReview.value = review
    capturePhase.value = 'review'
    // Bound retention for unattended reviews without relying on the PC clock.
    // A submitted batch is held for explicit recovery until its outcome is
    // known, its token expires, or the operator leaves this view.
    reviewIdleTimer = window.setTimeout(() => {
      reviewRetentionElapsed = true
      if (capturePhase.value !== 'review') return
      if (confirmationUncertain.value) {
        showVerifyStatus('Waktu untuk mengirim ulang konfirmasi sudah habis.')
      } else {
        resetCapture('Pemeriksaan sudah terlalu lama terbuka. Ambil dan periksa gambar kembali.')
      }
    }, 10 * 60_000)
    await focusReview()
  } catch (error) {
    if (currentFlow === flowVersion) {
      if (capturePhase.value === 'checking' && isAlreadyEnrolled(error)) {
        checkExistingEnrollment()
      } else {
        resetCapture(
          capturePhase.value === 'checking' ? formatReviewError(error) : formatError(error),
        )
      }
    }
  } finally {
    if (currentFlow === flowVersion) isStarting.value = false
  }
}

function clearReview(): void {
  window.clearInterval(confirmationTimer)
  confirmationWait.value = 0
  reviewAbort?.abort()
  reviewAbort = null
  if (reviewIdleTimer !== undefined) window.clearTimeout(reviewIdleTimer)
  reviewIdleTimer = undefined
  reviewRetentionElapsed = false
  reviewedCaptures = null
  captureReview.value = null
  confirmationUncertain.value = false
}

async function focusReview(): Promise<void> {
  await nextTick()
  reviewPanel.value?.focus()
}

function resetCapture(error: string | null = null, message: string | null = null): void {
  flowVersion += 1
  clearReview()
  isStarting.value = false
  capturePhase.value = 'ready'
  captureResult.value = null
  identityConfirmed.value = false
  captureIndex.value = 0
  captureError.value = error
  pageMessage.value = message
  stopCamera()
  stopLocalPreview()
  resumeCameraPreview()
  if (error) void nextTick().then(() => captureErrorElement.value?.focus())
}

function cancelCapture(): void {
  if (capturePhase.value === 'confirming' || confirmationUncertain.value) return
  const message =
    capturePhase.value === 'checking' || capturePhase.value === 'review'
      ? 'Pemeriksaan dibatalkan. Acuan wajah tidak disimpan.'
      : null
  resetCapture(null, message)
  void nextTick().then(() => identityCheckbox.value?.focus())
}

function cancelVerificationRead(): void {
  const active = verificationAbort
  verificationAbort = null
  isVerifyingEnrollment.value = false
  active?.abort()
}

function isAlreadyEnrolled(error: unknown): boolean {
  return (
    error instanceof ApiError && error.status === 409 && error.code === 'templates_already_enrolled'
  )
}

function checkExistingEnrollment(): void {
  showVerifyStatus('Acuan wajah sudah aktif saat permintaan diperiksa.', true)
  void verifyEnrollmentStatus()
}

function showVerifyStatus(message: string | null, checkingExisting = false): void {
  clearReview()
  verifyExistingEnrollment.value = checkingExisting
  enrollmentVerification.value = null
  cancelVerificationRead()
  captureError.value = message
  capturePhase.value = 'verify'
  void focusReview()
}

function checkSubmittedEnrollment(): void {
  if (
    capturePhase.value !== 'review' ||
    !confirmationUncertain.value ||
    (cameraSource.value === 'device' && document.hidden)
  )
    return
  // The operator chose a status read over an identical retry. Drop the draft;
  // this does not cancel or resend the prior confirmation on the server.
  showVerifyStatus(null)
  void verifyEnrollmentStatus()
}

async function verifyEnrollmentStatus(): Promise<void> {
  const classId = selectedClassId.value
  const studentId = selectedStudentId.value
  if (capturePhase.value !== 'verify' || isVerifyingEnrollment.value || !classId || !studentId) {
    return
  }
  const currentFlow = flowVersion
  const controller = new AbortController()
  verificationAbort = controller
  const isCurrent = () =>
    verificationAbort === controller &&
    !controller.signal.aborted &&
    currentFlow === flowVersion &&
    capturePhase.value === 'verify' &&
    classId === selectedClassId.value &&
    studentId === selectedStudentId.value
  isVerifyingEnrollment.value = true
  enrollmentVerification.value = null
  captureError.value = null
  try {
    const roster = await listClassEnrollmentStatus(classId, controller.signal)
    if (!isCurrent()) return
    const student = roster.find((entry) => entry.id === studentId)
    if (!student) {
      // Keep the original student visible long enough to explain what could
      // not be checked, rather than silently switching to another student.
      enrollmentVerification.value = 'student_missing'
      return
    }
    students.value = roster
    if (addingReference.value) {
      const active = await listFaceTemplates(student.id, controller.signal)
      if (!isCurrent()) return
      enrollmentVerification.value =
        new Set(active.map((item) => item.enrollment_batch_id)).size > 1 ? 'active' : 'not_active'
    } else
      enrollmentVerification.value =
        student.template_status === 'enrolled' ? 'active' : 'not_active'
  } catch (error) {
    if (!isCurrent()) return
    captureError.value =
      'Status siswa belum bisa diperiksa. ' + formatError(error) + ' Coba periksa lagi.'
  } finally {
    if (verificationAbort === controller) {
      verificationAbort = null
      isVerifyingEnrollment.value = false
    }
  }
}

function closeEnrollmentVerification(): void {
  if (capturePhase.value !== 'verify') return
  flowVersion += 1
  cancelVerificationRead()
  if (enrollmentVerification.value === 'student_missing') {
    students.value = students.value.filter((student) => student.id !== selectedStudentId.value)
  }
  enrollmentVerification.value = null
  captureError.value = null
  capturePhase.value = 'ready'
  selectedStudentId.value = ''
  identityConfirmed.value = false
}

async function confirmReviewedEnrollment(): Promise<void> {
  const review = captureReview.value
  const captures = reviewedCaptures
  if (
    capturePhase.value !== 'review' ||
    confirmationWait.value > 0 ||
    (cameraSource.value === 'device' && document.hidden) ||
    !review ||
    !captures ||
    selectedStudentId.value !== review.student_id
  )
    return
  capturePhase.value = 'confirming'
  captureError.value = null
  const currentFlow = ++flowVersion
  const previousOutcomeUnknown = confirmationUncertain.value
  try {
    const result = await confirmEnrollmentCaptures(
      review.student_id,
      captures,
      review.review_token,
      addingReference.value,
    )
    if (currentFlow !== flowVersion) return
    if (
      result.student_id !== review.student_id ||
      result.template_status !== 'enrolled' ||
      result.confirmation_required !== false ||
      !result.enrollment_batch_id
    ) {
      throw new EnrollmentCaptureError('Hasil simpan tidak cocok dengan hasil pemeriksaan.')
    }
    clearReview()
    additionalFor.value = ''
    captureResult.value = result
    students.value = students.value.map((item) =>
      item.id === review.student_id ? { ...item, template_status: result.template_status } : item,
    )
    capturePhase.value = 'saved'
    void loadActiveTemplates(review.student_id)
    await focusReview()
  } catch (error) {
    if (currentFlow !== flowVersion) return
    if (isAlreadyEnrolled(error)) {
      checkExistingEnrollment()
      return
    }
    if (error instanceof ApiError && error.status === 429 && !reviewRetentionElapsed) {
      capturePhase.value = 'review'
      confirmationWait.value = error.retryAfterSeconds ?? 60
      confirmationTimer = window.setInterval(() => {
        if (--confirmationWait.value <= 0) window.clearInterval(confirmationTimer)
      }, 1000)
      await focusReview()
      return
    }
    const transportUnknown =
      !(error instanceof ApiError) ||
      error.status === 0 ||
      error.status === 408 ||
      error.status >= 500 ||
      error.code === 'empty_response'
    if (transportUnknown && !reviewRetentionElapsed) {
      captureError.value =
        formatError(error) +
        ' Status simpan belum terkonfirmasi. Pilih periksa status tanpa mengirim ulang (foto sementara dibuang), atau coba lagi konfirmasi yang sama.'
      confirmationUncertain.value = true
      capturePhase.value = 'review'
      await focusReview()
      return
    }
    if (previousOutcomeUnknown || transportUnknown) {
      showVerifyStatus(formatError(error))
      return
    }
    resetCapture(formatError(error))
  }
}

function selectStudent(student: EnrollmentStudentStatus): void {
  if (isSelectionLocked.value || pendingRevokeRefresh.value?.studentId === student.id) return
  if (selectedStudentId.value === student.id && (isLoadingTemplates.value || templateWait.value))
    return
  pendingRevokeRefresh.value = null
  pageError.value = null
  selectedStudentId.value = student.id
  clearActiveTemplateRead()
  resetCapture()
  if (student.template_status === 'enrolled') void loadActiveTemplates(student.id)
}

function clearActiveTemplateRead(): void {
  window.clearInterval(templateRetryTimer)
  templateWait.value = 0
  activeTemplatesAbort?.abort()
  activeTemplatesAbort = null
  activeTemplates.value = []
  activeTemplatesLoadError.value = null
  isLoadingTemplates.value = false
}

async function loadActiveTemplates(studentId: string, autoRetry = true): Promise<void> {
  clearActiveTemplateRead()
  const controller = new AbortController()
  const classId = selectedClassId.value
  activeTemplatesAbort = controller
  isLoadingTemplates.value = true
  const isCurrent = () =>
    activeTemplatesAbort === controller &&
    !controller.signal.aborted &&
    selectedClassId.value === classId &&
    selectedStudentId.value === studentId
  try {
    const templates = await listFaceTemplates(studentId, controller.signal)
    if (isCurrent()) activeTemplates.value = templates
  } catch (error) {
    if (isCurrent()) {
      if (autoRetry && error instanceof ApiError && error.status === 429) {
        templateWait.value = error.retryAfterSeconds ?? 60
        templateRetryTimer = window.setInterval(() => {
          if (--templateWait.value > 0) return
          window.clearInterval(templateRetryTimer)
          if (selectedClassId.value === classId && selectedStudentId.value === studentId)
            void loadActiveTemplates(studentId, false)
        }, 1000)
        return
      }
      activeTemplatesLoadError.value = 'Daftar acuan belum bisa dimuat. ' + formatError(error)
    }
  } finally {
    if (isCurrent()) {
      activeTemplatesAbort = null
      isLoadingTemplates.value = false
    }
  }
}

function retryActiveTemplateRead(): void {
  const student = selectedStudent.value
  if (
    !student ||
    student.template_status !== 'enrolled' ||
    pendingRevokeRefresh.value !== null ||
    isLoadingTemplates.value ||
    isRevoking.value
  )
    return
  void loadActiveTemplates(student.id)
}

async function revokeSelectedTemplates(reason: string): Promise<void> {
  const templates = activeTemplates.value
  const student = selectedStudent.value
  if (templates.length === 0 || !student || isRevoking.value || pendingRevokeRefresh.value) return
  isRevoking.value = true
  pageError.value = null
  pageMessage.value = null
  const classId = selectedClassId.value
  let alreadyRevokedBatches = 0
  try {
    const templateByBatch = new Map<string, FaceTemplate>()
    for (const template of templates) {
      if (!templateByBatch.has(template.enrollment_batch_id)) {
        templateByBatch.set(template.enrollment_batch_id, template)
      }
    }
    for (const template of templateByBatch.values()) {
      try {
        await revokeFaceTemplate(template.id, reason)
      } catch (error) {
        if (!(error instanceof ApiError) || error.code !== 'face_template_already_revoked') {
          throw error
        }
        alreadyRevokedBatches += 1
      }
    }

    // Only enter read-only recovery once every write is acknowledged.
    pendingRevokeRefresh.value = {
      classId,
      studentId: student.id,
      studentName: student.full_name,
      acknowledgedBatches: [...templateByBatch.keys()],
      allAlreadyRevoked: alreadyRevokedBatches === templateByBatch.size,
    }
    showRevokeConfirm.value = false
    revokeReason.value = ''
    clearActiveTemplateRead()
    if (capturePhase.value === 'saved') {
      captureResult.value = null
      capturePhase.value = 'ready'
      identityConfirmed.value = false
    }
    await refreshRevokedStatus()
  } catch (error) {
    pageError.value = formatError(error)
  } finally {
    isRevoking.value = false
  }
}

async function refreshRevokedStatus(): Promise<void> {
  const pending = pendingRevokeRefresh.value
  if (!pending) return
  try {
    const [updatedRoster, refreshedTemplates] = await Promise.all([
      listClassEnrollmentStatus(pending.classId),
      listFaceTemplates(pending.studentId),
    ])
    if (pendingRevokeRefresh.value !== pending) return
    const updatedStudent = updatedRoster.find((item) => item.id === pending.studentId)
    const hasActiveTemplates = refreshedTemplates.length > 0
    if (
      refreshedTemplates.some((item) =>
        pending.acknowledgedBatches.includes(item.enrollment_batch_id),
      ) ||
      (updatedStudent && (updatedStudent.template_status === 'enrolled') !== hasActiveTemplates)
    ) {
      throw new EnrollmentCaptureError('Daftar acuan dan status siswa belum konsisten.')
    }
    students.value = updatedRoster
    selectedStudentId.value = updatedStudent?.id ?? ''
    activeTemplates.value = refreshedTemplates
    pendingRevokeRefresh.value = null
    if (!hasActiveTemplates) {
      pageMessage.value = pending.allAlreadyRevoked
        ? `${pending.studentName}: acuan wajah sudah dicabut sebelumnya. Status diperbarui.`
        : `${pending.studentName}: semua acuan wajah aktif sudah dicabut.` +
          (updatedStudent ? ' Siswa dapat didaftarkan ulang.' : '')
      if (updatedStudent && updatedStudent.template_status !== 'enrolled') resumeCameraPreview()
    } else {
      pageMessage.value =
        `${pending.studentName}: status disegarkan. ` +
        `${refreshedTemplates.length} acuan wajah aktif masih tersisa.`
    }
  } catch (error) {
    if (pendingRevokeRefresh.value === pending) {
      pageError.value =
        'Pencabutan diterima, tetapi status terbaru belum tersedia. ' + formatError(error)
    }
  }
}

async function retryRevokedStatus(): Promise<void> {
  if (!pendingRevokeRefresh.value || isRevoking.value) return
  isRevoking.value = true
  pageError.value = null
  try {
    await refreshRevokedStatus()
  } finally {
    isRevoking.value = false
  }
}

const selectedClassLabel = computed(
  () => classes.value.find((item) => item.id === selectedClassId.value)?.code ?? '',
)
const revokeReasonLength = computed(() => revokeReason.value.trim().length)
const revokeReasonValid = computed(
  () => revokeReasonLength.value >= 10 && revokeReasonLength.value <= 120,
)

function openRevokeConfirm(): void {
  revokeReason.value = ''
  showRevokeConfirm.value = true
}

async function confirmRevoke(): Promise<void> {
  if (!revokeReasonValid.value || isRevoking.value) return
  await revokeSelectedTemplates(revokeReason.value.trim())
}

function completeEnrollmentAndContinue(): void {
  if (!captureResult.value || !selectedStudent.value || isRevoking.value) return
  const nextStudent = nextEnrollmentStudent.value
  clearActiveTemplateRead()
  pendingRevokeRefresh.value = null
  selectedStudentId.value = nextStudent?.id ?? ''
  // Use the same fresh camera/lease transition as an explicit student change.
  resetCapture()

  if (nextStudent) {
    void nextTick().then(() => identityCheckbox.value?.focus())
    pageMessage.value = `${nextStudent.full_name} dipilih. Pastikan siswa yang benar sebelum memulai.`
    return
  }
  if (eligibleStudents.value.length) {
    pageMessage.value = 'Hasil ditutup. Masih ada siswa yang perlu didaftarkan di kelas ini.'
  } else {
    capturePhase.value = 'complete'
    pageMessage.value = 'Semua siswa yang dipilih untuk kelas ini sudah diproses.'
  }
}

function statusLabel(status: EnrollmentStudentStatus['template_status']): string {
  if (status === 'enrolled') return 'Terdaftar'
  if (status === 'needs_reenrollment') return 'Perlu daftar ulang'
  return 'Belum terdaftar'
}
</script>

<template>
  <div class="st-page" aria-label="Pendaftaran wajah siswa">
    <UiPageHeader
      eyebrow="Modul biometrik siswa"
      title="Pendaftaran Wajah Biometrik"
      description="Manajemen acuan biometrik siswa yang bersumber dari Data Master. Daftarkan siswa satu per satu; pastikan nama di layar sesuai dengan siswa di depan kamera."
    >
      <template #actions>
        <UiButton
          variant="secondary"
          type="button"
          :disabled="isLoading || isSelectionLocked"
          data-testid="sync-enrollment-master"
          @click="loadClasses"
          >Sinkron Master</UiButton
        >
      </template>
    </UiPageHeader>
    <p v-if="pageError" class="st-alert st-alert--error" role="alert">{{ pageError }}</p>
    <p v-if="pageMessage" class="st-alert st-alert--success" role="status">{{ pageMessage }}</p>

    <div class="st-kpi">
      <UiStat
        label="Siap & terverifikasi"
        :value="`${enrolledCount} siswa`"
        caption="Koleksi valid"
        tone="success"
      />
      <UiStat
        label="Belum terdaftar"
        :value="`${pendingCount} siswa`"
        caption="Perlu sesi pemotretan"
        tone="warning"
      />
    </div>

    <UiCard
      title="Pilih kelas dan siswa"
      subtitle="1. Data master siswa = identitas & keanggotaan kelas. 2. Pendaftaran wajah = data acuan wajah untuk presensi."
    >
      <template #header>
        <label class="st-field" style="min-width: 240px"
          ><span>Kelas</span>
          <UiSelect
            v-model="selectedClassId"
            aria-label="Pilih kelas"
            :disabled="isLoading || isSelectionLocked"
          >
            <option value="" disabled>Pilih kelas aktif</option>
            <option v-for="schoolClass in classes" :key="schoolClass.id" :value="schoolClass.id">
              {{ schoolClass.name }} · {{ schoolClass.academic_year }}
            </option>
          </UiSelect>
        </label>
      </template>
      <UiSearchInput
        v-model="rosterSearch"
        placeholder="Cari NIS atau nama siswa…"
        aria-label="Cari siswa"
      />
      <UiDataTable caption="Daftar siswa untuk pendaftaran wajah" :busy="isLoading">
        <thead>
          <tr>
            <th scope="col">Nomor siswa</th>
            <th scope="col">Nama lengkap</th>
            <th scope="col">Status acuan</th>
            <th scope="col" class="st-table__actions">Tindakan</th>
          </tr>
        </thead>
        <tbody>
          <tr v-if="isLoading">
            <td colspan="4" class="st-table__empty">
              <UiEmptyState title="Memuat kelas dan siswa…" />
            </td>
          </tr>
          <tr v-else-if="!selectedClassId">
            <td colspan="4" class="st-table__empty">
              <UiEmptyState
                :title="
                  classSelectionLost
                    ? 'Kelas sebelumnya tidak tersedia. Pilih kelas aktif lain jika ada.'
                    : 'Belum ada kelas aktif untuk dipilih.'
                "
              />
            </td>
          </tr>
          <tr v-else-if="rosterLoadFailed">
            <td colspan="4" class="st-table__empty">
              <UiEmptyState title="Gagal memuat siswa. Pilih Sinkron Master untuk mencoba lagi." />
            </td>
          </tr>
          <tr v-else-if="filteredStudents.length === 0">
            <td colspan="4" class="st-table__empty">
              <UiEmptyState
                :title="
                  rosterSearch.trim()
                    ? 'Tidak ada siswa yang cocok.'
                    : 'Belum ada siswa dalam kelas ini.'
                "
              />
            </td>
          </tr>
          <tr
            v-for="student in filteredStudents"
            v-else
            :key="student.id"
            :data-testid="`enrollment-student-${student.id}`"
            :class="{ 'st-list__item--active': student.id === selectedStudentId }"
          >
            <td class="st-table__mono">{{ student.student_number }}</td>
            <td>
              <span class="st-table__who"
                ><UiAvatar :name="student.full_name" />{{ student.full_name }}</span
              >
            </td>
            <td>
              <UiBadge
                :tone="
                  student.template_status === 'enrolled'
                    ? 'present'
                    : student.template_status === 'needs_reenrollment'
                      ? 'late'
                      : 'neutral'
                "
              >
                {{ statusLabel(student.template_status) }}
              </UiBadge>
            </td>
            <td class="st-table__actions">
              <UiRowAction
                :disabled="isSelectionLocked"
                :data-testid="`enrollment-select-${student.id}`"
                :title="
                  student.template_status === 'enrolled'
                    ? 'Kelola acuan wajah siswa'
                    : 'Pilih siswa untuk pendaftaran wajah'
                "
                icon="camera"
                @click="selectStudent(student)"
              >
                {{
                  student.id === selectedStudentId
                    ? 'Dipilih ✓'
                    : student.template_status === 'enrolled'
                      ? 'Kelola Acuan'
                      : 'Mulai Pendaftaran'
                }}
              </UiRowAction>
            </td>
          </tr>
        </tbody>
      </UiDataTable>
    </UiCard>

    <UiCard
      v-if="selectedStudent || capturePhase === 'complete'"
      :title="
        selectedStudent?.template_status === 'enrolled' && capturePhase === 'ready'
          ? 'Kelola acuan wajah'
          : 'Capture kamera'
      "
      :subtitle="
        selectedStudent
          ? `${selectedStudent.full_name} · ${selectedStudent.student_number}`
          : 'Pendaftaran kelas selesai'
      "
    >
      <template #header>
        <UiButton
          v-if="
            capturePhase === 'countdown' ||
            capturePhase === 'capturing' ||
            capturePhase === 'checking'
          "
          variant="secondary"
          type="button"
          data-testid="cancel-enrollment-capture"
          @click="cancelCapture"
          >Batalkan</UiButton
        >
      </template>
      <div v-if="selectedStudent" class="enrollment-view__capture-layout">
        <div
          v-if="showCaptureCamera"
          class="enrollment-view__source-toggle"
          role="radiogroup"
          aria-label="Sumber kamera"
        >
          <label>
            <input
              v-model="cameraSource"
              type="radio"
              value="device"
              name="camera-source"
              data-testid="enrollment-source-device"
              :disabled="isSelectionLocked"
            />
            Kamera perangkat ini
          </label>
          <label v-if="canUseLabCamera">
            <input
              v-model="cameraSource"
              type="radio"
              value="lab"
              name="camera-source"
              :disabled="!canSelectLabCamera"
              data-testid="enrollment-source-lab"
            />
            Kamera lab via AI Edge
          </label>
          <span class="enrollment-view__profile-label" data-testid="enrollment-ai-profile">{{
            profileLabel
          }}</span>
        </div>
        <div
          v-if="showCaptureCamera"
          :key="selectedStudentId"
          class="enrollment-view__preview-stack"
        >
          <div
            class="enrollment-view__camera-frame"
            :class="{ 'is-device': cameraSource === 'device' }"
            :style="
              cameraSource === 'device' && deviceAspect
                ? { aspectRatio: String(deviceAspect) }
                : undefined
            "
          >
            <video
              v-if="cameraSource === 'device'"
              ref="videoElement"
              class="enrollment-view__camera enrollment-view__camera--mirror"
              autoplay
              muted
              playsinline
              aria-label="Preview kamera siswa"
              data-testid="enrollment-camera"
              @loadeddata="refreshDeviceFrame"
              @playing="refreshDeviceFrame"
              @canplay="refreshDeviceFrame"
              @resize="refreshDeviceFrame"
              @pause="resetDeviceFrame"
              @waiting="resetDeviceFrame"
              @stalled="resetDeviceFrame"
              @emptied="resetDeviceFrame"
            />
            <FaceOverlay
              v-if="
                cameraSource === 'device' && !deviceTrackMuted && deviceFaceMesh.faces.value.length
              "
              :faces="deviceFaceMesh.faces.value"
              :image-width="deviceFaceMesh.frameSize.value.width"
              :image-height="deviceFaceMesh.frameSize.value.height"
              fit="contain"
              mirrored
              label="Wajah yang dipindai"
              class="enrollment-view__face-overlay"
              data-testid="enrollment-device-mesh"
            />
            <img
              v-else-if="
                cameraSource === 'lab' && labStreamSrc && !labStreamFailed && !localPreviewError
              "
              :key="labStreamKey"
              ref="labImageElement"
              :src="labStreamSrc"
              crossorigin="anonymous"
              class="enrollment-view__camera enrollment-view__camera--mirror"
              alt="Stream kamera lab dari agent"
              data-testid="enrollment-lab-stream"
              @error="handleLabStreamError"
              @load="handleLabStreamLoad"
            />
            <FaceOverlay
              v-if="cameraSource === 'lab' && labFaceMesh.faces.value.length"
              :faces="labFaceOverlays"
              :image-width="labFaceMesh.frameSize.value.width"
              :image-height="labFaceMesh.frameSize.value.height"
              fit="cover"
              mirrored
              label="Wajah yang dipindai"
              class="enrollment-view__face-overlay"
              data-testid="enrollment-lab-mesh"
            />
            <div
              v-if="
                (cameraSource === 'device' && (!deviceFrameReady || devicePreviewRetry)) ||
                (cameraSource === 'lab' && (!labStreamSrc || labStreamFailed || localPreviewError))
              "
              class="enrollment-view__camera-placeholder"
            >
              <svg viewBox="0 0 48 48" fill="none" aria-hidden="true">
                <rect x="5" y="11" width="28" height="26" rx="4" />
                <path d="m33 19 10-6v22l-10-6" />
                <circle cx="19" cy="24" r="6" />
              </svg>
              <span v-if="cameraSource === 'device' && devicePreviewError">{{
                devicePreviewError
              }}</span>
              <span v-else-if="cameraSource === 'device' && deviceTrackMuted">
                Kamera belum mengirim gambar. Tunggu hingga preview kembali bergerak.
              </span>
              <span v-else-if="cameraSource === 'device'">Membuka preview kamera…</span>
              <span v-else-if="localPreviewError">{{ localPreviewError }}</span>
              <span v-else-if="isOpeningLocalPreview">Menghubungkan ke kamera AI_EDGE…</span>
              <span v-else-if="streamRetryTimer" data-testid="enrollment-lab-retry-status">
                Koneksi stream terputus; sistem mencoba ulang otomatis.
              </span>
              <span v-else>Stream kamera lab belum tersedia.</span>
              <UiButton
                v-if="cameraSource === 'lab'"
                variant="secondary"
                size="sm"
                type="button"
                :disabled="isOpeningLocalPreview"
                data-testid="retry-lab-stream"
                @click="retryLabStream"
              >
                Coba lagi
              </UiButton>
              <UiButton
                v-else-if="(devicePreviewError || devicePreviewRetry) && secureDeviceOrigin"
                variant="secondary"
                size="sm"
                type="button"
                :aria-disabled="devicePreviewRetry ? 'true' : undefined"
                @click="retryDevicePreview"
              >
                {{ devicePreviewRetry ? 'Memuat ulang preview…' : 'Muat ulang preview' }}
              </UiButton>
            </div>
            <span
              v-if="capturePhase === 'countdown'"
              class="enrollment-view__countdown"
              aria-live="polite"
              >{{ countdownValue }}</span
            >
          </div>
          <div
            v-if="cameraSource === 'lab'"
            class="enrollment-view__face-guidance"
            :class="`is-${cameraObservation?.state ?? 'pending'}`"
            role="status"
            data-testid="enrollment-face-guidance"
          >
            <span class="enrollment-view__face-guidance-dot" aria-hidden="true" />
            <span>
              <strong>{{ cameraObservationLabel }}</strong>
              <small>{{ cameraObservationMessage }}</small>
              <small v-if="!localPreviewError" data-testid="enrollment-lab-mesh-status">{{
                labMeshStatus
              }}</small>
            </span>
          </div>
          <div
            v-else
            ref="deviceCameraGuidance"
            class="enrollment-view__face-guidance"
            :class="`is-${deviceCameraGuidanceTone}`"
            role="status"
            tabindex="-1"
            data-testid="enrollment-device-guidance"
          >
            <span class="enrollment-view__face-guidance-dot" aria-hidden="true" />
            <span>
              <strong>{{ deviceCameraGuidanceLabel }}</strong>
              <small>{{ deviceCameraGuidanceMessage }}</small>
            </span>
          </div>
        </div>
        <UiButton
          v-if="showCaptureCamera && canRetryFaceMesh"
          variant="secondary"
          size="sm"
          type="button"
          data-testid="retry-enrollment-mesh"
          @click="retryFaceMesh"
          >Muat ulang panduan wajah</UiButton
        >

        <div
          class="enrollment-view__capture-info"
          :class="{ 'enrollment-view__capture-info--wide': !showCaptureCamera }"
        >
          <p
            v-if="captureError"
            ref="captureErrorElement"
            class="st-alert st-alert--error enrollment-view__capture-error"
            role="alert"
            tabindex="-1"
            data-testid="enrollment-capture-error"
          >
            {{ captureError }}
          </p>
          <section
            v-if="showCaptureCamera && cameraSource === 'device'"
            class="enrollment-view__quality-panel"
            aria-label="Panduan kualitas kamera"
            data-testid="enrollment-live-quality"
          >
            <div class="enrollment-view__quality-heading">
              <strong>Panduan kualitas langsung</strong>
              <small>Perkiraan lokal</small>
            </div>
            <ul v-if="qualityChecks.length" class="enrollment-view__quality-checks">
              <li v-for="(check, index) in qualityChecks" :key="index" :class="'is-' + check.tone">
                <span class="st-material-icon" aria-hidden="true">{{
                  check.tone === 'ready'
                    ? 'check_circle'
                    : check.tone === 'adjust'
                      ? 'info'
                      : 'schedule'
                }}</span>
                <span>{{ check.label }}</span>
              </li>
            </ul>
            <p v-else>
              Posisikan satu wajah di tengah, gunakan cahaya dari depan, dan tahan posisi sesaat.
            </p>
            <small class="enrollment-view__quality-note"
              >Panduan ini tidak mengirim gambar atau memastikan kelulusan. Server memeriksa setiap
              foto.</small
            >
          </section>
          <p
            v-if="
              capturePhase === 'ready' &&
              (addingReference || selectedStudent.template_status !== 'enrolled')
            "
            id="enrollment-save-notice"
            class="st-alert"
            data-testid="enrollment-save-notice"
          >
            Empat gambar akan dikirim ke server untuk diperiksa. Pemeriksaan tidak menyimpan acuan
            wajah. Acuan baru aktif jika Anda memilih “Simpan dan aktifkan acuan”. Lanjutkan hanya
            jika sekolah sudah mengizinkan pendaftaran siswa ini.
          </p>
          <label
            v-if="
              capturePhase === 'ready' &&
              (addingReference || selectedStudent.template_status !== 'enrolled')
            "
            class="enrollment-view__confirm"
            data-testid="enrollment-identity-check"
          >
            <input
              ref="identityCheckbox"
              v-model="identityConfirmed"
              type="checkbox"
              data-testid="enrollment-identity-confirmation"
              aria-describedby="enrollment-save-notice"
            />
            <span>
              Saya memastikan wajah di kamera adalah
              <strong>{{ selectedStudent.full_name }}</strong>
              (NIS {{ selectedStudent.student_number }}) dan mengizinkan pengambilan serta
              pengiriman gambar untuk pemeriksaan awal.
            </span>
          </label>
          <p
            v-if="capturePhase === 'countdown'"
            class="enrollment-view__instruction"
            aria-live="polite"
          >
            Bersiap. Pengambilan gambar dimulai dalam {{ countdownValue }} detik.
          </p>
          <p
            v-else-if="capturePhase === 'capturing'"
            class="enrollment-view__instruction"
            aria-live="polite"
          >
            Pengambilan {{ captureIndex }} dari 4.
          </p>
          <p
            v-if="capturePhase === 'capturing' && capturePoseStep"
            class="enrollment-view__capture-pose"
            aria-live="polite"
            data-testid="enrollment-capture-pose"
          >
            <strong>{{ capturePoseStep.label }}</strong>
            <span>{{ capturePoseStep.guidance }}</span>
          </p>
          <div
            v-else-if="capturePhase === 'checking' || capturePhase === 'confirming'"
            class="enrollment-view__processing"
            role="status"
            aria-live="polite"
            aria-busy="true"
            data-testid="enrollment-processing-status"
          >
            <span class="enrollment-view__processing-spinner" aria-hidden="true" />
            <div>
              <strong>
                {{
                  capturePhase === 'checking'
                    ? 'Mengirim dan memeriksa 4 gambar'
                    : 'Menyimpan dan mengaktifkan acuan wajah'
                }}
              </strong>
              <p v-if="capturePhase === 'checking'">Pemeriksaan ini tidak menyimpan acuan wajah.</p>
              <p v-else>Tunggu hasil sebelum melanjutkan ke siswa berikutnya.</p>
            </div>
          </div>
          <section
            v-else-if="capturePhase === 'review' && captureReview"
            ref="reviewPanel"
            tabindex="-1"
            aria-labelledby="enrollment-review-title"
            data-testid="enrollment-review"
          >
            <h3 id="enrollment-review-title">
              Periksa hasil untuk {{ selectedStudent.full_name }}
            </h3>
            <p class="enrollment-view__instruction">
              NIS {{ selectedStudent.student_number }}. {{ captureReview.accepted_frames }} dari 4
              gambar diterima, {{ captureReview.rejected_frames }} tidak digunakan.
            </p>
            <ul
              v-if="captureReview.frame_issues?.length"
              class="enrollment-view__review-issues"
              data-testid="enrollment-review-issues"
              aria-label="Alasan foto tidak digunakan"
            >
              <li v-for="issue in captureReview.frame_issues" :key="issue.field + issue.code">
                <strong>{{ issue.field }}:</strong> {{ issue.message }}
              </li>
            </ul>
            <p v-if="!confirmationUncertain">
              Pemeriksaan ini belum menyimpan acuan. Simpan untuk mengaktifkan
              {{ captureReview.template_count }} acuan wajah untuk presensi.
            </p>
            <p
              v-if="duplicateWarnings.length"
              class="st-alert st-alert--error"
              role="alert"
              data-testid="enrollment-lookalike-warning"
            >
              Sistem menemukan kemungkinan kemiripan dengan acuan siswa lain. Ini bukan kepastian
              identitas. Pastikan identitas siswa benar sebelum menyimpan.
            </p>
            <p v-if="confirmationWait" role="status">
              Foto masih tersedia. Coba simpan kembali dalam {{ confirmationWait }} detik tanpa
              mengambil ulang.
            </p>
            <div class="enrollment-view__review-actions">
              <UiButton
                v-if="!confirmationUncertain"
                variant="secondary"
                type="button"
                data-testid="cancel-enrollment-review"
                @click="cancelCapture"
                >Batalkan pemeriksaan</UiButton
              >
              <UiButton
                v-else
                variant="secondary"
                type="button"
                data-testid="check-enrollment-confirmation-status"
                @click="checkSubmittedEnrollment"
                >Periksa status tanpa kirim ulang</UiButton
              >
              <UiButton
                variant="primary"
                type="button"
                data-testid="confirm-enrollment-captures"
                :disabled="confirmationWait > 0"
                @click="confirmReviewedEnrollment"
                >{{
                  confirmationUncertain
                    ? 'Coba lagi konfirmasi yang sama'
                    : 'Simpan dan aktifkan acuan'
                }}</UiButton
              >
            </div>
          </section>
          <section
            v-else-if="capturePhase === 'verify'"
            ref="reviewPanel"
            tabindex="-1"
            aria-labelledby="enrollment-verify-title"
          >
            <h3 id="enrollment-verify-title">
              {{
                enrollmentVerification === 'active'
                  ? 'Acuan wajah aktif terverifikasi'
                  : verifyExistingEnrollment
                    ? 'Periksa acuan wajah yang sudah terdaftar'
                    : 'Status simpan belum terkonfirmasi'
              }}
            </h3>
            <p>
              Periksa status {{ selectedStudent.full_name }} sebelum mencoba pendaftaran baru.
              Pemeriksaan ini tidak mengirim gambar atau menyimpan acuan.
            </p>
            <p
              v-if="enrollmentVerification"
              role="status"
              data-testid="enrollment-verification-result"
            >
              {{
                enrollmentVerification === 'active'
                  ? 'Acuan wajah aktif ditemukan untuk ' + selectedStudent.full_name + '.'
                  : enrollmentVerification === 'not_active'
                    ? verifyExistingEnrollment
                      ? 'Acuan wajah aktif tidak terlihat lagi. Periksa lagi sebelum mengambil ulang.'
                      : 'Belum terlihat acuan wajah aktif. Hasil kiriman sebelumnya belum dipastikan; periksa lagi sebelum mengambil ulang.'
                    : 'Siswa ini tidak ditemukan di daftar kelas. Periksa akses atau penempatan siswa sebelum melanjutkan.'
              }}
            </p>
            <div class="enrollment-view__review-actions">
              <UiButton variant="secondary" type="button" @click="closeEnrollmentVerification"
                >Kembali ke daftar siswa</UiButton
              >
              <UiButton
                variant="primary"
                type="button"
                data-testid="verify-enrollment-status"
                :aria-busy="isVerifyingEnrollment"
                :disabled="isVerifyingEnrollment"
                @click="verifyEnrollmentStatus"
                >{{
                  isVerifyingEnrollment ? 'Memeriksa status…' : 'Periksa status siswa'
                }}</UiButton
              >
            </div>
          </section>
          <template v-else-if="capturePhase === 'saved' && captureResult">
            <h3 ref="reviewPanel" tabindex="-1">Acuan wajah disimpan</h3>
            <p class="enrollment-view__instruction" role="status">
              {{ captureResult.accepted_frames }} dari 4 gambar diterima,
              {{ captureResult.rejected_frames }} tidak digunakan.
              {{ captureResult.template_count }} acuan wajah berhasil disimpan untuk siswa ini.
              Tombol di bawah hanya menutup hasil atau memilih siswa berikutnya.
            </p>
            <p
              v-if="duplicateWarnings.length"
              class="st-alert st-alert--error"
              role="alert"
              data-testid="enrollment-lookalike-warning"
            >
              Sistem menemukan kemungkinan kemiripan dengan acuan wajah siswa lain. Ini bukan
              kepastian identitas. Acuan siswa ini sudah aktif. Periksa kembali identitas; jika
              keliru, gunakan “Cabut acuan wajah untuk daftar ulang” di bawah.
            </p>
            <UiButton
              variant="primary"
              type="button"
              data-testid="continue-enrollment"
              :disabled="isRevoking"
              @click="completeEnrollmentAndContinue"
            >
              {{ nextEnrollmentStudent ? 'Ke siswa berikutnya' : 'Tutup hasil' }}
            </UiButton>
          </template>
          <div v-else-if="capturePhase === 'complete'" class="enrollment-view__instruction">
            Semua siswa yang dapat diproses sudah selesai.
          </div>
          <div
            v-if="
              capturePhase === 'countdown' ||
              capturePhase === 'capturing' ||
              capturePhase === 'checking' ||
              capturePhase === 'confirming'
            "
            class="enrollment-view__progress"
            role="progressbar"
            aria-label="Kemajuan pendaftaran"
            :aria-valuenow="progressPercent ?? undefined"
            :aria-valuetext="
              progressPercent === null
                ? capturePhase === 'checking'
                  ? 'Mengirim dan memeriksa empat gambar'
                  : 'Menyimpan acuan wajah'
                : `${progressPercent}%`
            "
            :aria-busy="capturePhase === 'checking' || capturePhase === 'confirming'"
            aria-valuemin="0"
            aria-valuemax="100"
          >
            <span
              :class="{ 'enrollment-view__progress--indeterminate': progressPercent === null }"
              :style="progressPercent === null ? undefined : { width: `${progressPercent}%` }"
            />
          </div>
          <p v-if="capturePhase === 'capturing'" class="st-table__muted">
            {{ captureIndex }} dari 4 gambar
          </p>
          <p
            v-if="capturePhase === 'saved' && captureResult"
            class="enrollment-view__result-status"
            role="status"
          >
            Status: {{ statusLabel(captureResult.template_status) }}
          </p>
          <div
            v-if="
              selectedStudent.template_status === 'enrolled' &&
              (capturePhase === 'ready' || capturePhase === 'saved')
            "
            class="enrollment-view__revoke"
          >
            <p class="st-table__muted">
              Acuan wajah aktif:
              {{
                pendingRevokeRefresh
                  ? 'menunggu verifikasi'
                  : templateWait
                    ? 'daftar dimuat ulang otomatis dalam ' + templateWait + ' detik'
                    : isLoadingTemplates
                      ? 'memuat…'
                      : activeTemplatesLoadError
                        ? 'belum tersedia'
                        : activeTemplates.length
              }}
            </p>
            <p v-if="activeTemplatesLoadError" class="st-alert st-alert--error" role="alert">
              {{ activeTemplatesLoadError }}
            </p>
            <UiButton
              v-if="activeTemplatesLoadError"
              variant="outlined"
              type="button"
              data-testid="retry-enrollment-templates"
              :disabled="isLoadingTemplates || isRevoking"
              @click="retryActiveTemplateRead"
            >
              Muat ulang daftar acuan
            </UiButton>
            <UiButton
              v-if="pendingRevokeRefresh"
              variant="outlined"
              type="button"
              data-testid="retry-revoked-enrollment-status"
              :disabled="isRevoking"
              @click="retryRevokedStatus"
            >
              Muat ulang status pencabutan
            </UiButton>
            <UiButton
              v-if="capturePhase === 'ready' && canAddReference"
              type="button"
              variant="secondary"
              :disabled="isLoadingTemplates || isRevoking || !!pendingRevokeRefresh"
              data-testid="add-reference"
              @click="toggleAdditional"
            >
              {{ addingReference ? 'Batalkan tambahan' : 'Tambah acuan dari kamera lain' }}
            </UiButton>
            <p v-if="addingReference">
              Acuan lama tetap aktif. Gunakan kamera kedua dan tatap lensa tanpa menoleh. Minimal 3
              dari 4 foto harus cocok dengan acuan siswa ini.
            </p>
            <UiButton
              v-if="!addingReference"
              variant="secondary"
              type="button"
              data-testid="revoke-enrollment-template"
              :disabled="isLoadingTemplates || isRevoking || activeTemplates.length === 0"
              @click="openRevokeConfirm"
            >
              {{ isRevoking ? 'Mencabut…' : 'Cabut acuan wajah untuk daftar ulang' }}
            </UiButton>
            <p
              v-if="
                capturePhase === 'saved' &&
                !pendingRevokeRefresh &&
                !activeTemplatesLoadError &&
                !isLoadingTemplates &&
                !activeTemplates.length
              "
              class="st-table__muted"
            >
              Jika daftar acuan belum tersedia, muat ulang halaman dan pilih siswa ini kembali untuk
              mencabutnya.
            </p>
            <UiModal
              v-if="showRevokeConfirm"
              title="Cabut Acuan Wajah Siswa?"
              @close="showRevokeConfirm = false"
            >
              <p class="st-modal__eyebrow">Konfirmasi kritis</p>
              <p v-if="selectedStudent" class="st-identityline" data-testid="revoke-identity">
                <UiAvatar :name="selectedStudent.full_name" />
                <span>
                  <strong>{{ selectedStudent.full_name }}</strong
                  ><br />
                  <span class="st-table__muted"
                    >NIS: {{ selectedStudent.student_number
                    }}<span v-if="selectedClassLabel"> · {{ selectedClassLabel }}</span></span
                  >
                </span>
              </p>
              <p class="st-alert st-alert--error" role="note">
                <strong>Peringatan dampak:</strong>
                Setelah pencabutan, acuan wajah siswa ini tidak lagi dipakai untuk presensi.
                Daftarkan ulang acuan wajah sebelum siswa kembali memakai kamera.
              </p>
              <div class="st-fieldhead">
                <label for="revoke-reason">Alasan pencabutan *</label>
                <span class="st-charcount" aria-live="polite"
                  >{{ revokeReasonLength }}/120 karakter</span
                >
              </div>
              <UiTextarea
                id="revoke-reason"
                v-model="revokeReason"
                data-testid="revoke-reason-input"
                maxlength="120"
                rows="3"
                placeholder="Contoh: Acuan lama sering gagal dicocokkan."
                :invalid="revokeReasonLength > 0 && !revokeReasonValid"
              />
              <p class="st-table__muted">Alasan wajib diisi (minimal 10 karakter).</p>
              <template #footer>
                <UiButton variant="secondary" type="button" @click="showRevokeConfirm = false"
                  >Batal</UiButton
                >
                <UiButton
                  variant="danger"
                  type="button"
                  data-testid="confirm-revoke-template"
                  :disabled="!revokeReasonValid || isRevoking"
                  @click="confirmRevoke"
                >
                  <span class="st-material-icon" aria-hidden="true">person_remove</span>
                  {{ isRevoking ? 'Mencabut…' : 'Ya, cabut acuan' }}
                </UiButton>
              </template>
            </UiModal>
          </div>
          <UiButton
            v-if="
              capturePhase === 'ready' &&
              selectedStudent &&
              (addingReference || selectedStudent.template_status !== 'enrolled')
            "
            variant="primary"
            type="button"
            data-testid="start-enrollment-capture"
            :disabled="isLoading || isSelectionLocked || !canStartCapture || !identityConfirmed"
            :title="
              cameraSource === 'lab' && !canStartCapture ? cameraObservationMessage : undefined
            "
            @click="startEnrollment"
          >
            {{
              selectedStudent.template_status === 'needs_reenrollment'
                ? 'Ambil & periksa gambar baru'
                : 'Ambil & periksa gambar'
            }}
          </UiButton>
        </div>
      </div>
    </UiCard>
  </div>
</template>

<style scoped>
.enrollment-view__capture-info--wide {
  grid-column: 1 / -1;
}

.enrollment-view__review-actions {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-3);
  margin-top: var(--space-4);
}

.enrollment-view__countdown {
  z-index: 3;
}
.enrollment-view__preview-stack {
  grid-template-columns: minmax(0, 1fr);
  align-self: start;
  min-width: 0;
  display: grid;
  gap: 8px;
}
.enrollment-view__camera-frame {
  width: 100%;
  min-width: 0;
  justify-self: center;
  align-self: start;
}
.enrollment-view__camera-frame.is-device {
  max-height: 65dvh;
}
.enrollment-view__camera-frame.is-device video {
  position: absolute;
  inset: 0;
  object-fit: contain;
  border: 0;
  border-radius: 0;
  box-shadow: none;
}
.enrollment-view__camera {
  transform: none;
}

.enrollment-view__camera--mirror {
  transform: scaleX(-1);
}

.enrollment-view__face-overlay {
  z-index: 1;
}

.enrollment-view__face-guidance {
  position: static;
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 12px;
  border: 1px solid rgb(255 255 255 / 16%);
  border-radius: 12px;
  color: #f7fbff;
  background: rgb(12 21 31 / 84%);
  box-shadow: 0 8px 24px rgb(0 0 0 / 18%);
  backdrop-filter: blur(8px);
  font-size: 0.78rem;
  line-height: 1.4;
  pointer-events: none;
}

.enrollment-view__face-guidance > span:last-child {
  display: grid;
  gap: 2px;
}

.enrollment-view__face-guidance small {
  color: #d0d9e4;
}

.enrollment-view__face-guidance-dot {
  width: 9px;
  height: 9px;
  flex: 0 0 9px;
  border-radius: 50%;
  background: #91a0b2;
  box-shadow: 0 0 0 4px rgb(145 160 178 / 16%);
}

.enrollment-view__face-guidance.is-ready .enrollment-view__face-guidance-dot {
  background: #51e2ab;
  box-shadow: 0 0 0 4px rgb(81 226 171 / 18%);
}

.enrollment-view__face-guidance.is-adjust .enrollment-view__face-guidance-dot,
.enrollment-view__face-guidance.is-multiple_faces .enrollment-view__face-guidance-dot {
  background: #ffc66d;
  box-shadow: 0 0 0 4px rgb(255 198 109 / 18%);
}

.enrollment-view__face-guidance.is-unavailable .enrollment-view__face-guidance-dot {
  background: #ff807a;
  box-shadow: 0 0 0 4px rgb(255 128 122 / 18%);
}
.enrollment-view__source-toggle {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 16px;
}
.enrollment-view__profile-label {
  margin-inline-start: auto;
  color: var(--st-text-muted);
  font-size: 0.78rem;
  font-weight: 600;
}
.enrollment-view__capture-error {
  white-space: pre-line;
  overflow-wrap: anywhere;
}
.enrollment-view__quality-panel {
  display: grid;
  gap: 9px;
  padding: 12px 14px;
  border: 1px solid var(--border-color-light);
  border-radius: 12px;
  background: var(--bg-surface-secondary, #f6f8fa);
}
.enrollment-view__quality-heading {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 4px 12px;
}
.enrollment-view__quality-heading small,
.enrollment-view__quality-note {
  color: var(--st-text-muted);
  font-size: 0.75rem;
}
.enrollment-view__quality-panel p,
.enrollment-view__quality-checks {
  margin: 0;
  font-size: 0.82rem;
}
.enrollment-view__quality-checks,
.enrollment-view__review-issues {
  list-style: none;
  padding: 0;
  display: grid;
  gap: 7px;
}
.enrollment-view__quality-checks li {
  display: flex;
  align-items: flex-start;
  gap: 8px;
}
.enrollment-view__quality-checks .st-material-icon {
  font-size: 1rem;
  margin-top: 2px;
  flex-shrink: 0;
  color: var(--st-text-muted);
}
.enrollment-view__quality-checks .is-ready .st-material-icon {
  color: #18744a;
}
.enrollment-view__quality-checks .is-adjust .st-material-icon {
  color: #926018;
}
.enrollment-view__review-issues {
  padding: 10px 12px;
  border-radius: 8px;
  background: var(--bg-surface-secondary, #f6f8fa);
  font-size: 0.82rem;
}
</style>
