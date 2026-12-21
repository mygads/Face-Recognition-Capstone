<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { useRoute } from 'vue-router'
import { useAuthStore } from '../stores/auth'
import FaceOverlay from '../components/FaceOverlay.vue'
import { useFaceLandmarks } from '../composables/useFaceLandmarks'
import { ApiError } from '../api/client'
import {
  closeCaptureLease,
  getCaptureCapabilities,
  getCaptureReceipt,
  openCaptureLease,
  renewCaptureLease,
  sendCaptureAttempt,
  verifyPreviewIdentity,
  type IdentityPreviewReceipt,
  type CaptureLease,
  type CaptureReceipt,
} from '../api/browserCapture'
import {
  cameraMeter,
  frameHint,
  burstStream,
  canStreamCapture,
  captureFrameBurst,
  StalledCameraError,
  delay,
  ensureCaptureEligible,
} from '../utils/browserCaptureFrames'
import {
  blinkCue,
  participantClock,
  foreground,
  cameraCue,
  captureGuidance,
  previewGuidanceText,
  retryGuidance,
} from '../utils/captureGuidance'
import { blinkCapture } from '../utils/blinkCapture'
import { focusRange, setFocus } from '../utils/webcamFocus'

const props = defineProps<{
  previewOnly?: boolean
  publicPreview?: boolean
  kioskMode?: boolean
  kioskGrant?: string
  kioskSessionId?: string
  kioskContext?: string
  kioskStats?: string
}>()
const route = useRoute()
const auth = useAuthStore()
const sessionId = computed(() =>
  props.kioskMode ? (props.kioskSessionId ?? '') : String(route.params.sessionId ?? ''),
)
const automaticCamera = computed(() => Boolean(props.previewOnly || props.kioskMode))
const hasKioskGrant = computed(() => Boolean(props.kioskMode && props.kioskGrant))
const kioskGrantInvalid = ref(false)
const kioskAuthorized = computed(
  () => props.kioskMode && hasKioskGrant.value && available.value && !!sessionId.value,
)
let kioskConfiguration = 0
let leaseGrant: string | undefined
let capabilityGeneration = 0
let automaticGeneration = 0
let returning = false
const capabilityLoading = ref(false)
const canPreviewIdentity = computed(() =>
  Boolean(
    props.previewOnly &&
    !props.publicPreview &&
    auth.account &&
    auth.hasActiveSession() &&
    (auth.account.roles.includes('ADMIN') ||
      auth.account.permissions.includes('enrollment_manage')),
  ),
)
const identityPreviewReady = ref(false)
const previewAgreed = ref(false)
const previewReceipt = shallowRef<IdentityPreviewReceipt | null>(null)
const previewMessage = ref('')
let previewController: AbortController | null = null
let previewEpoch = 0
let previewArmed = true

type Framing = 'auto' | 'wide' | 'standard'
const focusLabel = import.meta.env.VITE_WEBCAM_FOCUS_LABEL?.trim()
const focusDistance = Number(import.meta.env.VITE_WEBCAM_FOCUS_DISTANCE)
const webcamContrast = Number(import.meta.env.VITE_WEBCAM_CONTRAST?.trim() || NaN)
const focusAvailable = ref(false)
const mirrorVideo = ref(true)
const profileSize = { width: { ideal: 800 }, height: { ideal: 600 }, aspectRatio: { ideal: 4 / 3 } }
const useStableFocus = ref(true)
const framing = ref<Framing>('auto')
const autoStandard = ref(false)
let framingRetries = 0
const standardFrame = computed(() => framing.value === 'standard' || autoStandard.value)
const video = ref<HTMLVideoElement | null>(null)
const station = ref<HTMLElement | null>(null)
const stream = shallowRef<MediaStream | null>(null)
const lease = shallowRef<CaptureLease | null>(null)
const enabled = ref(false)
const agreed = ref(false)
const diagnosticMode = ref(false)
const diagnosticOnly = computed(() => props.previewOnly || route.name === 'browser-camera-test')
const needsManualRetry = ref(false)
const waitingForNextParticipant = ref(false)
const unresolvedReceipt = ref(false)
let retryInterrupted = false
const starting = ref(false)
// A native permission dialog can briefly hide the document on mobile.
let awaitingCameraPermission = false
const scanning = ref(false)
const scanStage = ref('')
const capturePercent = ref<number | null>(null)
const cameraRatio = ref(4 / 3)
function updateCameraRatio() {
  const el = video.value
  if (el?.videoWidth && el.videoHeight) cameraRatio.value = el.videoWidth / el.videoHeight
}
function updateProgress(done: number, total: number) {
  capturePercent.value = Math.round((100 * done) / total)
}
// Interpolate only completed capture work. Upload and inference have no known percentage.
const displayPercent = ref(0)
watch(
  capturePercent,
  (value, _, onCleanup) => {
    if (value === 0) {
      displayPercent.value = 0
      return
    }
    const target = value ?? 100
    const from = displayPercent.value
    const start = performance.now()
    let frame: number
    function tick(now: number) {
      const fraction = Math.max(0, Math.min(1, (now - start) / 100))
      displayPercent.value = Math.round(from + (target - from) * fraction)
      if (fraction < 1) frame = requestAnimationFrame(tick)
    }
    frame = requestAnimationFrame(tick)
    onCleanup(() => cancelAnimationFrame(frame))
  },
  { flush: 'sync' },
)
const confirmationSeconds = ref('')
const participant = participantClock()
let retryPending = false
const retryAt = ref(0)
let retryCount = 0
let previewRetryAt = 0
// This quota follows the operator even when the face disappears or consent changes.
let previewQuotaUntil = 0
const previewWait = ref(0)
function pausePreview(seconds: number) {
  previewQuotaUntil = Math.max(previewQuotaUntil, performance.now() + seconds * 1000)
}
let previewRetries = 0
const previewGuidance = captureGuidance()
const autoRetryReasons = new Set([
  'frame_blurry',
  'no_roster_match',
  'face_not_verified',
  'no_face',
  'face_too_small',
  'lighting_out_of_range',
  'multiple_faces',
])
function retryDelay(count: number) {
  return Math.min(6000, 850 * 2 ** Math.min(count, 3))
}
const scanDuration = ref('')
const available = ref(false)
const cameras = ref<MediaDeviceInfo[]>([])
const cameraId = ref('')
const selectableCameras = computed(() => {
  const ids = new Set<string>()
  return cameras.value.filter((camera) => {
    if (
      !camera.deviceId ||
      ['default', 'communications'].includes(camera.deviceId) ||
      ids.has(camera.deviceId)
    )
      return false
    ids.add(camera.deviceId)
    return true
  })
})
const fullscreenActive = ref(false)
const showCameraPicker = computed(
  () => !fullscreenActive.value && selectableCameras.value.length > 1,
)
const error = ref('')
const notice = ref('Aktifkan kamera untuk memulai.')
const receipt = shallowRef<CaptureReceipt | null>(null)
const autoScan = ref(true)
watch(autoScan, () => clearBlink())
const armed = ref(true)
let lastBlur = false
const guidance = captureGuidance()
const positionHint = ref('')
const detailMeter = cameraMeter()
const qualityHint = ref('')
let measuredAt = 0
let allowStreaming = true
// The worker already bounds its rate and keeps a single frame in flight.
// Use the shared visual budget rather than forcing four landmark updates per second.
const blink = blinkCapture()
const snapshot = document.createElement('canvas')
const blinkHint = ref('')
const lowChin = ref(false)
function clearBlink() {
  lowChin.value = false
  blink.reset()
  blinkHint.value = ''
  snapshot.width = 0
}
const landmarks = useFaceLandmarks(video, enabled, {
  snapshot: () =>
    !scanning.value &&
    (props.previewOnly
      ? canPreviewIdentity.value &&
        identityPreviewReady.value &&
        previewAgreed.value &&
        previewArmed &&
        !previewWait.value
      : !diagnosticMode.value && armed.value && !!lease.value && (autoScan.value || retryPending))
      ? snapshot
      : undefined,
})
function blinkFrames() {
  const face = selection.value.targets[0]
  if (!face || !snapshot.width || scanning.value) return
  const frames = blink.sample(face, snapshot, performance.now())
  const cue = blinkCue(face, lowChin.value)
  lowChin.value = cue.low
  blinkHint.value = frames ? '' : cue.text
  return frames
}
let generation = 0
let controller = new AbortController()
let renewTimer: ReturnType<typeof setInterval> | undefined
let receiptTimer: ReturnType<typeof setTimeout> | undefined
let mounted = true

const continuousFace = ref(false)
const receiptSuccess = computed(
  () => receipt.value?.outcome === 'recorded' || receipt.value?.outcome === 'already_recorded',
)
const receiptTime = computed(() =>
  receipt.value?.attendance_at
    ? new Intl.DateTimeFormat('id-ID', {
        dateStyle: 'medium',
        timeStyle: 'medium',
        timeZone: 'Asia/Jakarta',
      }).format(new Date(receipt.value.attendance_at))
    : '',
)
const selection = computed(() => foreground(landmarks.faces.value, cameraRatio.value))
const faceCount = computed(() => selection.value.targets.length)
const help = computed(() =>
  scanning.value
    ? 'Sedang memverifikasi di server...'
    : starting.value
      ? 'Membuka kamera...'
      : !enabled.value
        ? notice.value
        : landmarks.state.value !== 'ready'
          ? landmarks.state.value === 'unavailable'
            ? 'Muat ulang panduan wajah atau minta petugas mencatat kehadiran.'
            : 'Menyiapkan deteksi wajah…'
          : faceCount.value > 1
            ? 'Pastikan hanya satu peserta berada di depan kamera.'
            : waitingForNextParticipant.value
              ? 'Peserta berikutnya: kosongkan area kamera terlebih dahulu.'
              : !armed.value
                ? notice.value
                : faceCount.value === 0
                  ? 'Arahkan satu wajah ke kamera.'
                  : blinkHint.value ||
                    positionHint.value ||
                    'Posisikan wajah di tengah dan tahan sebentar.',
)

function message(err: unknown) {
  if (err instanceof ApiError) return err.message
  if (err instanceof DOMException && err.name === 'NotAllowedError')
    return 'Izin kamera ditolak. Izinkan kamera di pengaturan browser.'
  if (err instanceof DOMException && err.name === 'NotReadableError')
    return 'Kamera sedang digunakan atau tidak dapat diakses.'
  return err instanceof Error ? err.message : 'Terjadi kendala pada kamera.'
}

function clearIdentityPreview(rearm = true) {
  clearBlink()
  previewEpoch++
  previewController?.abort()
  if (previewController) scanning.value = false
  previewController = null
  previewReceipt.value = null
  previewMessage.value = ''
  previewGuidance.reset()
  previewRetryAt = 0
  previewWait.value = 0
  previewRetries = 0
  previewArmed = rearm
}

async function scanIdentityPreview(initial: HTMLCanvasElement[]) {
  if (
    performance.now() < previewQuotaUntil ||
    !canPreviewIdentity.value ||
    !identityPreviewReady.value ||
    !previewAgreed.value ||
    !enabled.value ||
    !previewArmed ||
    scanning.value ||
    !video.value ||
    document.hidden ||
    landmarks.state.value !== 'ready' ||
    faceCount.value !== 1
  )
    return
  const epoch = ++previewEpoch
  const controller = new AbortController()
  previewController = controller
  const signal = controller.signal
  const eligible = () =>
    epoch === previewEpoch &&
    enabled.value &&
    canPreviewIdentity.value &&
    identityPreviewReady.value &&
    previewAgreed.value &&
    !document.hidden &&
    landmarks.state.value === 'ready' &&
    faceCount.value === 1
  scanning.value = true
  previewArmed = false
  snapshot.width = 0
  const retryBlur = previewReceipt.value?.reason === 'frame_blurry'
  previewReceipt.value = null
  previewWait.value = 0
  capturePercent.value = 0
  previewMessage.value = 'Tahan posisi sebentar.'
  try {
    const bytes = await captureFrameBurst(
      video.value,
      5,
      signal,
      eligible,
      (done, total) => {
        if (epoch === previewEpoch) updateProgress(done, total)
      },
      selection.value.targets[0],
      retryBlur,
      undefined,
      initial,
      focusAvailable.value,
    )
    ensureCaptureEligible(signal, eligible)
    capturePercent.value = null
    previewMessage.value = 'Memverifikasi wajah...'
    const result = await verifyPreviewIdentity(bytes, signal, pausePreview)
    if (!eligible() || signal.aborted) return
    previewReceipt.value = result
    // One fallback on the same physical camera. Do not change devices,
    // identity rules, consent or the server's interval when reframing.
    if (
      result.outcome === 'retry' &&
      (result.reason === 'face_not_verified' || result.reason === 'frame_blurry')
    ) {
      framingRetries++
      if (
        framingRetries >= 2 &&
        framing.value === 'auto' &&
        !standardFrame.value &&
        cameraRatio.value > 1.5 &&
        cameraId.value &&
        window.matchMedia('(pointer: fine) and (min-width: 761px) and (min-height: 521px)').matches
      ) {
        autoStandard.value = true
        await restartAutomaticCamera()
        return
      }
    } else framingRetries = 0
    if (result.outcome === 'retry' || result.outcome === 'busy') {
      previewRetryAt = performance.now() + retryDelay(previewRetries++)
      previewGuidance.reset()
    }
    previewMessage.value =
      result.outcome === 'verified'
        ? ''
        : result.outcome === 'busy'
          ? 'Menunggu giliran. Kamera tetap aktif.'
          : previewGuidanceText(result.reason)
  } catch (err) {
    if (epoch === previewEpoch && !signal.aborted) {
      if (err instanceof StalledCameraError) {
        previewRetryAt = performance.now() + retryDelay(previewRetries++)
        previewMessage.value = 'Menunggu gambar baru. Kamera akan mencoba lagi otomatis.'
        previewGuidance.reset()
        return
      }
      if (err instanceof ApiError && err.status === 429) {
        pausePreview(err.retryAfterSeconds ?? 60)
        previewWait.value = Math.ceil((previewQuotaUntil - performance.now()) / 1000)
        previewRetryAt = previewQuotaUntil
        previewMessage.value = 'Pemeriksaan dijeda sementara.'
        previewGuidance.reset()
        return
      }
      previewMessage.value =
        err instanceof ApiError ? err.message : 'Pemeriksaan identitas gagal. Coba lagi.'
    }
  } finally {
    if (epoch === previewEpoch) {
      scanning.value = false
      previewController = null
    }
  }
}
function retryIdentityPreview() {
  previewRetryAt = 0
  previewArmed = true
  previewMessage.value = ''
}
watch(previewAgreed, () => {
  framingRetries = 0
  clearIdentityPreview()
})
watch(canPreviewIdentity, (allowed) => {
  if (!allowed) {
    previewAgreed.value = false
    clearIdentityPreview()
  }
})

async function stop(text = 'Kamera dihentikan.') {
  clearIdentityPreview()
  generation++
  controller.abort()
  controller = new AbortController()
  if (renewTimer) clearInterval(renewTimer)
  if (receiptTimer) clearTimeout(receiptTimer)
  renewTimer = undefined
  receiptTimer = undefined
  const previous = lease.value
  const previousGrant = leaseGrant
  leaseGrant = undefined
  lease.value = null
  enabled.value = false
  diagnosticMode.value = false
  needsManualRetry.value = false
  waitingForNextParticipant.value = false
  unresolvedReceipt.value = false
  scanning.value = false
  starting.value = false
  awaitingCameraPermission = false
  stream.value?.getTracks().forEach((track) => track.stop())
  stream.value = null
  if (video.value) video.value.srcObject = null
  receipt.value = null
  armed.value = true
  guidance.reset()
  participant.reset()
  retryPending = false
  scanDuration.value = ''
  positionHint.value = ''
  lastBlur = false
  retryAt.value = 0
  retryCount = 0
  notice.value = text
  if (previous) {
    try {
      await closeCaptureLease(previous.id, previousGrant)
    } catch {
      /* expiry is the safety fallback */
    }
  }
}

async function renew(active: number) {
  if (active !== generation || !lease.value) return
  try {
    const next = await renewCaptureLease(lease.value.id, controller.signal, leaseGrant)
    if (active === generation) lease.value = next
  } catch (err) {
    if (active === generation) {
      error.value = message(err)
      await stop('Izin kamera berakhir atau sesi ditutup.')
    }
  }
}

async function start(localTest = false) {
  if (
    (!localTest &&
      (props.kioskMode
        ? !kioskAuthorized.value
        : !available.value || !agreed.value || diagnosticOnly.value)) ||
    starting.value ||
    enabled.value ||
    document.hidden
  )
    return
  if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) {
    error.value = 'Kamera membutuhkan HTTPS atau localhost dan browser yang mendukung.'
    return
  }
  diagnosticMode.value = localTest
  starting.value = true
  awaitingCameraPermission = true
  notice.value = 'Izinkan akses kamera jika browser meminta izin.'
  error.value = ''
  const active = ++generation
  const signal = controller.signal
  const grant = props.kioskMode ? props.kioskGrant : undefined
  try {
    const selected = cameraId.value
    const useProfile =
      !!focusLabel &&
      Number.isFinite(focusDistance) &&
      (canPreviewIdentity.value || !localTest) &&
      window.matchMedia('(pointer: fine)').matches
    // On return visits request the camera's native 4:3 mode from the start.
    // Switching a running HD stream can leave the browser downscaling it.
    if (
      useProfile &&
      framing.value === 'auto' &&
      !cameras.value.length &&
      navigator.mediaDevices.enumerateDevices
    ) {
      const devices = await navigator.mediaDevices.enumerateDevices().catch(() => [])
      if (active !== generation || signal.aborted) return
      cameras.value = devices.filter((c) => c.kind === 'videoinput')
    }
    const preferred = selected
      ? cameras.value.find((c) => c.deviceId === selected)
      : cameras.value[0]
    const preset = useProfile && framing.value === 'auto' && preferred?.label === focusLabel
    const nativeSize = { resizeMode: { ideal: 'none' } }
    const media = await navigator.mediaDevices.getUserMedia({
      audio: false,
      video: {
        ...(preset
          ? profileSize
          : canPreviewIdentity.value && standardFrame.value
            ? { width: { ideal: 640 }, height: { ideal: 480 }, aspectRatio: { ideal: 4 / 3 } }
            : { width: { ideal: 1280 }, height: { ideal: 720 } }),
        frameRate: { ideal: 30, max: 30 },
        ...(preset ? nativeSize : {}),
        ...(selected ? { deviceId: { exact: selected } } : { facingMode: { ideal: 'user' } }),
      },
    })
    if (!mounted || active !== generation || signal.aborted) {
      media.getTracks().forEach((track) => track.stop())
      return
    }
    awaitingCameraPermission = false
    if (document.hidden) {
      media.getTracks().forEach((track) => track.stop())
      await stop('Kamera belum diaktifkan. Kembali ke halaman ini, lalu coba lagi.')
      return
    }
    stream.value = media
    const track = media.getVideoTracks()[0]
    mirrorVideo.value = track?.getSettings?.().facingMode !== 'environment'
    focusAvailable.value = false
    if (useProfile && track?.label === focusLabel) {
      try {
        const range = focusRange(track)
        if (range && range.min === 0 && range.max === 1023 && range.step === 1) {
          if (framing.value === 'auto' && !preset) {
            await track.applyConstraints({
              ...nativeSize,
              ...profileSize,
              frameRate: { ideal: 30, max: 30 },
            })
          }
          if (active !== generation) return
          const applied = await setFocus(
            track,
            useStableFocus.value ? focusDistance : null,
            webcamContrast,
          )
          if (active !== generation) return
          focusAvailable.value = applied
          if (!applied) await setFocus(track, null)
          if (applied && useStableFocus.value) await delay(450, signal)
        }
      } catch {
        if (active === generation) {
          focusAvailable.value = false
          await setFocus(track, null).catch(() => false)
        }
      }
      if (active !== generation || signal.aborted) return
    }
    if (!video.value) throw new Error('Elemen video belum siap.')
    video.value.srcObject = media
    await video.value.play()
    updateCameraRatio()
    if (active !== generation) return
    if (document.hidden) {
      await stop('Kamera dihentikan untuk menjaga privasi.')
      return
    }
    if (!localTest) {
      const opened = await openCaptureLease(sessionId.value, signal, grant)
      if (!mounted || active !== generation) {
        void closeCaptureLease(opened.id, grant).catch(() => undefined)
        return
      }
      leaseGrant = grant
      lease.value = opened
    }
    // The camera selector is optional. Some mobile browsers reject device
    // enumeration despite having granted a working stream.
    try {
      const devices = await navigator.mediaDevices.enumerateDevices()
      if (active === generation) {
        const actual = media.getVideoTracks()[0]?.getSettings().deviceId
        cameras.value = devices.filter((device) => device.kind === 'videoinput')
        // Enumerate after permission and keep the actual hardware selection.
        if (actual && cameras.value.some((camera) => camera.deviceId === actual))
          cameraId.value = actual
      }
    } catch {
      if (active === generation) cameras.value = []
    }
    if (active !== generation) return
    if (document.hidden) {
      await stop('Kamera dihentikan untuk menjaga privasi.')
      return
    }
    for (const track of media.getVideoTracks())
      track.addEventListener(
        'ended',
        () => {
          if (active === generation) {
            error.value = 'Kamera terputus. Coba sambungkan lagi.'
            void stop('Kamera tidak tersedia.')
          }
        },
        { once: true },
      )
    enabled.value = true
    armed.value = true
    notice.value = localTest
      ? 'Uji lokal aktif. Tidak ada gambar atau presensi dikirim ke server.'
      : 'Kamera siap.'
    if (!localTest) renewTimer = setInterval(() => void renew(active), 30000)
  } catch (err) {
    if (active === generation) {
      error.value = message(err)
      await stop('Kamera tidak dapat dimulai.')
    }
  } finally {
    if (active === generation) {
      starting.value = false
      awaitingCameraPermission = false
    }
  }
}

async function resolveReceipt(
  leaseId: string,
  attemptId: string,
  signal: AbortSignal,
  grant?: string,
): Promise<CaptureReceipt> {
  for (let index = 0; index < 12; index++) {
    signal.throwIfAborted()
    try {
      const result = await getCaptureReceipt(leaseId, attemptId, signal, grant)
      if (result.outcome !== 'checking') return result
    } catch (err) {
      if (err instanceof ApiError && ![0, 404, 503].includes(err.status)) throw err
      signal.throwIfAborted()
    }
    await delay(500, signal)
  }
  throw new Error('Hasil belum terkonfirmasi. Periksa catatan sesi sebelum memindai ulang.')
}

async function scan(initial: HTMLCanvasElement[]) {
  const current = lease.value
  if (
    !enabled.value ||
    diagnosticMode.value ||
    scanning.value ||
    !armed.value ||
    unresolvedReceipt.value ||
    !current ||
    !video.value ||
    document.hidden
  )
    return
  if (landmarks.state.value !== 'ready' || faceCount.value !== 1) return
  const active = generation
  const signal = controller.signal
  const grant = leaseGrant
  let submitted = false
  let receiptUnresolved = false
  snapshot.width = 0
  const retryBlur = needsManualRetry.value && lastBlur
  lastBlur = false
  const scanStarted = performance.now()
  const detectedAt = participant.start()
  retryPending = false
  scanDuration.value = ''
  continuousFace.value = landmarks.state.value === 'ready' && faceCount.value === 1
  scanning.value = true
  retryInterrupted = false
  const eligible = () =>
    active === generation &&
    enabled.value &&
    lease.value?.id === current.id &&
    !document.hidden &&
    !retryInterrupted &&
    landmarks.state.value === 'ready' &&
    faceCount.value === 1
  needsManualRetry.value = false
  waitingForNextParticipant.value = false
  armed.value = false
  error.value = ''
  receipt.value = null
  if (receiptTimer) clearTimeout(receiptTimer)
  try {
    const attempt = crypto.randomUUID()
    if (!video.value) throw new Error('Kamera tidak tersedia.')
    capturePercent.value = 0
    scanStage.value = 'Memindai wajah'
    notice.value = 'Pastikan wajah terlihat utuh dan tahan posisi sebentar.'
    const count = current.frames_per_attempt ?? 5
    const upload = allowStreaming && canStreamCapture() ? burstStream(count) : null
    let pending: Promise<{ value: CaptureReceipt } | { error: unknown }> | undefined
    let bytes: ArrayBuffer
    try {
      bytes = await captureFrameBurst(
        video.value,
        current.frames_per_attempt ?? 5,
        signal,
        eligible,
        (done, total) => {
          if (active === generation) updateProgress(done, total)
        },
        landmarks.state.value === 'ready' ? selection.value.targets[0] : undefined,
        retryBlur,
        upload
          ? (frame) => {
              upload.push(frame)
              pending ??= sendCaptureAttempt(current.id, attempt, upload.body, signal, grant).then(
                (value) => ({ value }),
                (error) => ({ error }),
              )
            }
          : undefined,
        initial,
        focusAvailable.value,
      )
      ensureCaptureEligible(signal, eligible)
    } catch (err) {
      upload?.abort()
      throw err
    }
    capturePercent.value = null
    scanStage.value = 'Memverifikasi wajah'
    notice.value = 'Tunggu konfirmasi presensi.'
    let result: CaptureReceipt
    try {
      submitted = true
      receiptUnresolved = true
      if (upload && pending) {
        upload.finish(bytes)
        const response = await pending
        if ('error' in response) {
          allowStreaming = false
          // Some HTTP/2 proxies reject streaming POST. Retry the identical
          // packet once under the same idempotency key while still eligible.
          const failure = response.error
          if (
            !(failure instanceof ApiError) ||
            ![0, 411, 501].includes(failure.status) ||
            !eligible()
          )
            throw failure
          result = await sendCaptureAttempt(current.id, attempt, bytes, signal, grant)
        } else result = response.value
      } else result = await sendCaptureAttempt(current.id, attempt, bytes, signal, grant)
    } catch (err) {
      signal.throwIfAborted()
      if (!(err instanceof ApiError) || ![0, 502, 503, 504].includes(err.status)) throw err
      scanStage.value = 'Memeriksa catatan presensi'
      notice.value = 'Koneksi terganggu. Jangan pindai ulang dulu.'
      result = await resolveReceipt(current.id, attempt, signal, grant)
    }
    if (result.outcome === 'checking') {
      scanStage.value = 'Memeriksa catatan presensi'
      result = await resolveReceipt(current.id, attempt, signal, grant)
    }
    receiptUnresolved = false
    if (active !== generation) return
    receipt.value = result
    lastBlur = result.outcome === 'retry' && result.reason === 'frame_blurry'
    const confirmedAt = performance.now()
    if (detectedAt !== undefined) {
      scanDuration.value = ((confirmedAt - detectedAt) / 1000).toFixed(1).replace('.', ',')
    }
    if (result.outcome === 'recorded' || result.outcome === 'already_recorded') {
      confirmationSeconds.value = ((confirmedAt - scanStarted) / 1000).toFixed(1).replace('.', ',')
      try {
        const metric = 'presensi.capture-to-confirmation'
        performance.clearMeasures(metric)
        performance.measure(metric, { start: scanStarted, end: confirmedAt })
        if (detectedAt !== undefined) {
          const fromFace = 'presensi.face-to-confirmation'
          performance.clearMeasures(fromFace)
          performance.measure(fromFace, { start: detectedAt, end: confirmedAt })
        }
      } catch {
        // Older browsers may not support User Timing Level 3. Keep the receipt.
      }
    }
    waitingForNextParticipant.value =
      result.outcome === 'recorded' || result.outcome === 'already_recorded'
    needsManualRetry.value =
      result.outcome === 'retry' || result.outcome === 'busy' || result.outcome === 'unavailable'
    if (
      props.kioskMode &&
      (result.outcome === 'busy' ||
        (result.outcome === 'retry' && autoRetryReasons.has(result.reason ?? ''))) &&
      landmarks.state.value === 'ready'
    ) {
      retryAt.value =
        performance.now() +
        Math.max(result.reason === 'no_roster_match' ? 2500 : 0, retryDelay(retryCount++))
    } else {
      retryAt.value = 0
      retryCount = 0
    }
    if (result.outcome === 'session_closed') {
      await stop('Sesi sudah ditutup.')
      return
    }
    notice.value =
      result.outcome === 'busy'
        ? 'Server sedang sibuk. Siapkan peserta untuk pemindaian ulang.'
        : result.outcome === 'unavailable'
          ? 'AI belum siap. Gunakan presensi manual bila diperlukan.'
          : result.outcome === 'retry'
            ? retryAt.value
              ? retryGuidance(result.reason, true)
              : retryGuidance(result.reason)
            : 'Hasil presensi terkonfirmasi.'
    receiptTimer = setTimeout(() => {
      if (active === generation) receipt.value = null
    }, 4500)
  } catch (err) {
    if (active === generation) {
      if (props.kioskMode && !submitted && !signal.aborted && err instanceof StalledCameraError) {
        needsManualRetry.value = true
        retryAt.value = performance.now() + retryDelay(retryCount++)
        notice.value = 'Menunggu gambar baru. Kamera akan mencoba lagi otomatis.'
        return
      }
      if (props.kioskMode && !submitted && retryInterrupted && !signal.aborted) {
        armed.value = true
        positionHint.value = ''
        notice.value = 'Posisikan satu wajah di tengah kamera.'
        return
      }
      error.value = message(err)
      // Re-arm only if no unresolved submission could have committed attendance.
      unresolvedReceipt.value = receiptUnresolved
      needsManualRetry.value = !receiptUnresolved
      notice.value = receiptUnresolved
        ? 'Hasil belum terkonfirmasi. Periksa catatan sesi sebelum memindai ulang.'
        : 'Pemindaian gagal. Silakan coba lagi.'
      if (err instanceof ApiError && [401, 403, 409].includes(err.status))
        await stop('Izin kamera atau sesi tidak aktif.')
    }
  } finally {
    if (active === generation) {
      scanning.value = false
      if (!retryAt.value) participant.reset()
      guidance.reset()
    }
  }
}

function retryCapture() {
  if (scanning.value || !needsManualRetry.value || unresolvedReceipt.value) return
  if (landmarks.state.value !== 'ready' || faceCount.value !== 1) return
  armed.value = true
  retryAt.value = 0
  guidance.reset()
  retryPending = true
  receipt.value = null
  error.value = ''
  notice.value = 'Tahan posisi sebentar.'
  positionHint.value = notice.value
}

function armOnce() {
  retryPending = true
}
function prepareNextParticipant() {
  if (!waitingForNextParticipant.value || unresolvedReceipt.value) return
  waitingForNextParticipant.value = false
  armed.value = true
  receipt.value = null
}

watch(landmarks.faces, () => {
  const face = selection.value.targets[0]
  if (!enabled.value || faceCount.value !== 1 || !video.value || !face) qualityHint.value = ''
  else if (!scanning.value && performance.now() - measuredAt > 180) {
    measuredAt = performance.now()
    qualityHint.value = frameHint(detailMeter(video.value, face))
  }
  if (faceCount.value !== 1 || landmarks.state.value !== 'ready') clearBlink()
  if (props.previewOnly && enabled.value) {
    if (faceCount.value !== 1 || landmarks.state.value !== 'ready') {
      previewWait.value = 0
      if (previewController || previewReceipt.value || previewMessage.value)
        clearIdentityPreview(true)
      previewGuidance.reset()
    } else {
      const now = performance.now()
      previewWait.value =
        previewAgreed.value && !scanning.value && (previewArmed || previewRetryAt > 0)
          ? Math.max(0, Math.ceil((Math.max(previewQuotaUntil, previewRetryAt) - now) / 1000))
          : 0
      if (previewRetryAt && now >= previewRetryAt && !scanning.value) {
        previewArmed = true
        previewRetryAt = 0
        previewGuidance.reset()
      }
      positionHint.value = previewGuidance.update(selection.value.targets, now, cameraRatio.value)
      if (
        previewArmed &&
        !previewWait.value &&
        previewAgreed.value &&
        !positionHint.value &&
        identityPreviewReady.value &&
        !scanning.value
      ) {
        const frames = blinkFrames()
        if (frames) void scanIdentityPreview(frames)
      } else if (positionHint.value) clearBlink()
    }
    return
  }
  if (faceCount.value !== 1) continuousFace.value = false
  if (scanning.value && faceCount.value !== 1) retryInterrupted = true
  if (!enabled.value || diagnosticMode.value || scanning.value || landmarks.state.value !== 'ready')
    return
  const now = performance.now()
  const cleared = participant.observe(
    faceCount.value,
    now,
    (autoScan.value || retryPending) && armed.value,
  )
  if (faceCount.value === 0) {
    guidance.reset()
    if (cleared && !unresolvedReceipt.value) {
      retryPending = false
      retryAt.value = 0
      retryCount = 0
      if (waitingForNextParticipant.value || needsManualRetry.value) {
        receipt.value = null
        scanDuration.value = ''
        notice.value = 'Kamera siap.'
      }
      waitingForNextParticipant.value = false
      armed.value = true
      needsManualRetry.value = false
    }
  } else {
    if (
      retryAt.value &&
      now >= retryAt.value &&
      faceCount.value === 1 &&
      needsManualRetry.value &&
      !unresolvedReceipt.value
    ) {
      retryCapture()
      participant.observe(faceCount.value, now, true)
    }
    positionHint.value = guidance.update(selection.value.targets, now, cameraRatio.value)
    if (
      (autoScan.value || retryPending) &&
      armed.value &&
      faceCount.value === 1 &&
      !positionHint.value
    ) {
      const frames = blinkFrames()
      if (frames) void scan(frames)
    } else if (positionHint.value) clearBlink()
  }
})
// Automatic preview is a camera lifecycle feature, not biometric consent.
// Only an authorized, approved and supervised active kiosk may open a lease.
async function restartAutomaticCamera() {
  if (!automaticCamera.value || !mounted || document.hidden) return
  const next = ++automaticGeneration
  await stop('Menyiapkan kamera...')
  if (!mounted || next !== automaticGeneration || document.hidden) return
  error.value = ''
  await start(!kioskAuthorized.value)
}
async function changeCamera() {
  autoStandard.value = false
  framingRetries = 0
  if (automaticCamera.value) await restartAutomaticCamera()
}
watch(agreed, (value) => {
  if (!props.kioskMode && !value) void stop('Persetujuan dibatalkan.')
})
async function configureKiosk() {
  const current = ++kioskConfiguration
  automaticGeneration++
  available.value = false
  await stop('Menyiapkan kamera...')
  if (!mounted || current !== kioskConfiguration) return
  await refreshCapabilities()
  if (!mounted || current !== kioskConfiguration) return
  if (!document.hidden) await restartAutomaticCamera()
  else returning = true
}
watch([sessionId, () => props.kioskGrant], () => {
  if (props.kioskMode) void configureKiosk()
  else void stop('Sesi berubah. Aktifkan kembali secara manual.')
})
watch(
  () => auth.account?.id,
  () => {
    previewQuotaUntil = 0
    if (props.kioskMode) return
    if (props.previewOnly) {
      previewAgreed.value = false
      clearIdentityPreview()
      void refreshCapabilities()
    } else if (!automaticCamera.value) void stop('Akun berubah. Aktifkan kembali secara manual.')
  },
)
function visibilityChanged() {
  if (!document.hidden) {
    if (automaticCamera.value && returning) {
      returning = false
      if (!starting.value && !enabled.value && !error.value) void restartAutomaticCamera()
    }
    return
  }
  if (automaticCamera.value) returning = true
  if (props.previewOnly) previewAgreed.value = false
  // Idle tab changes must not replace the initial guidance. While the
  // permission request is pending there are no owned tracks or leases;
  // the resolution handler discards any stream returned while hidden.
  if (awaitingCameraPermission && !stream.value && !lease.value) return
  if (!starting.value && !enabled.value && !stream.value && !lease.value) return
  void stop('Kamera dihentikan untuk menjaga privasi.')
}

function pageHidden() {
  automaticGeneration++
  returning = automaticCamera.value
  // A navigation or BFCache transition cancels even a pending permission
  // request. The generation guard releases late streams on resolution.
  if (starting.value || enabled.value || stream.value || lease.value)
    void stop('Kamera dihentikan untuk menjaga privasi.')
}
function pageShown() {
  if (
    automaticCamera.value &&
    returning &&
    !document.hidden &&
    !enabled.value &&
    !starting.value &&
    !error.value
  ) {
    returning = false
    void restartAutomaticCamera()
  }
}
function syncFullscreen() {
  fullscreenActive.value = Boolean(document.fullscreenElement)
}
async function fullscreen() {
  try {
    if (document.fullscreenElement) await document.exitFullscreen()
    else if (station.value?.requestFullscreen) await station.value.requestFullscreen()
  } catch {
    error.value = 'Mode layar penuh tidak tersedia pada browser ini.'
  }
}
async function refreshCapabilities() {
  const active = ++capabilityGeneration
  available.value = false
  identityPreviewReady.value = false
  capabilityLoading.value = false
  kioskGrantInvalid.value = false
  if (
    (diagnosticOnly.value && !canPreviewIdentity.value) ||
    (props.kioskMode && !hasKioskGrant.value)
  )
    return
  capabilityLoading.value = true
  try {
    const capabilities = await getCaptureCapabilities(
      props.kioskMode ? props.kioskGrant : undefined,
    )
    if (!mounted || active !== capabilityGeneration) return
    identityPreviewReady.value =
      canPreviewIdentity.value && capabilities.identity_preview_enabled === true
    available.value = !diagnosticOnly.value && capabilities.enabled
    if (!available.value && !props.kioskMode && !diagnosticOnly.value)
      notice.value = 'Profil AI Web Central belum aktif atau belum disetujui.'
  } catch (err) {
    if (mounted && active === capabilityGeneration) {
      if (props.kioskMode && err instanceof ApiError && [401, 403].includes(err.status))
        kioskGrantInvalid.value = true
      if (!props.kioskMode && !diagnosticOnly.value) error.value = message(err)
    }
  } finally {
    if (active === capabilityGeneration) capabilityLoading.value = false
  }
}
onMounted(() => {
  syncFullscreen()
  document.addEventListener('visibilitychange', visibilityChanged)
  document.addEventListener('fullscreenchange', syncFullscreen)
  window.addEventListener('pagehide', pageHidden)
  window.addEventListener('pageshow', pageShown)
  if (props.kioskMode) {
    void configureKiosk()
    return
  }
  void refreshCapabilities()
  if (automaticCamera.value) {
    if (document.hidden) returning = true
    else void restartAutomaticCamera()
  }
})
watch(diagnosticOnly, () => {
  void refreshCapabilities()
})
onBeforeUnmount(() => {
  mounted = false
  capabilityGeneration++
  automaticGeneration++
  document.removeEventListener('visibilitychange', visibilityChanged)
  document.removeEventListener('fullscreenchange', syncFullscreen)
  window.removeEventListener('pagehide', pageHidden)
  window.removeEventListener('pageshow', pageShown)
  void stop()
})
</script>

<template>
  <section
    ref="station"
    class="capture-page"
    :class="{
      'capture-page--kiosk': kioskMode,
      'capture-page--preview': previewOnly,
      'capture-page--public': publicPreview,
    }"
  >
    <button
      v-if="!kioskMode && fullscreenActive"
      type="button"
      class="capture-fullscreen-close"
      aria-label="Keluar layar penuh"
      title="Keluar layar penuh"
      data-testid="browser-fullscreen-close"
      @click="fullscreen"
    >
      <span aria-hidden="true">✕</span>
    </button>
    <header v-if="!kioskMode && !fullscreenActive" class="capture-header">
      <div>
        <p class="eyebrow">AI WEB CENTRAL</p>
        <h1>
          {{
            props.previewOnly
              ? 'Preview Kamera'
              : diagnosticOnly
                ? 'Uji kamera browser'
                : 'Presensi kamera browser'
          }}
        </h1>
        <p>
          {{
            diagnosticOnly
              ? 'Periksa kamera dan panduan wajah tanpa mencatat presensi.'
              : 'Verifikasi langsung oleh server. Kamera hanya aktif selama Anda mengawasi peserta.'
          }}
        </p>
      </div>
      <RouterLink v-if="!diagnosticOnly" :to="{ name: 'session-detail', params: { sessionId } }"
        >Kembali ke sesi / presensi manual</RouterLink
      >
      <RouterLink v-else-if="props.publicPreview" :to="{ name: 'presensi' }"
        >Kembali ke layar presensi</RouterLink
      >
      <RouterLink v-else-if="props.previewOnly" :to="{ name: 'dashboard' }"
        >Kembali ke dashboard</RouterLink
      >
      <RouterLink v-else :to="{ name: 'sessions' }">Kembali ke sesi</RouterLink>
    </header>
    <div
      v-if="
        !automaticCamera ||
        (!kioskMode && !fullscreenActive) ||
        (canPreviewIdentity && identityPreviewReady) ||
        (!enabled && !starting)
      "
      class="capture-controls"
    >
      <label v-if="canPreviewIdentity && identityPreviewReady" class="preview-permission">
        <input v-model="previewAgreed" type="checkbox" data-testid="identity-preview-toggle" />
        Peserta setuju dan saya mengawasi
      </label>
      <label v-if="!diagnosticOnly && !kioskMode"
        ><input v-model="agreed" type="checkbox" /> Saya memastikan pemindaian diawasi dan
        penggunaan biometrik telah disetujui.</label
      >
      <div class="capture-buttons">
        <button
          v-if="!diagnosticOnly && !automaticCamera"
          type="button"
          :disabled="!available || !agreed || starting || enabled"
          @click="start(false)"
        >
          {{ starting ? 'Membuka kamera...' : 'Aktifkan kamera' }}
        </button>
        <button
          v-if="!automaticCamera"
          type="button"
          :disabled="starting || enabled"
          @click="start(true)"
        >
          {{ starting && diagnosticMode ? 'Membuka kamera...' : 'Uji kamera saja' }}
        </button>
        <button
          v-if="!automaticCamera"
          type="button"
          :disabled="!enabled && !starting"
          @click="stop()"
        >
          Hentikan
        </button>
        <button v-else-if="!enabled && !starting" type="button" @click="restartAutomaticCamera">
          Coba lagi
        </button>
        <button
          v-if="!kioskMode && !fullscreenActive"
          type="button"
          aria-label="Layar penuh"
          title="Layar penuh"
          data-testid="browser-fullscreen-open"
          @click="fullscreen"
        >
          <svg
            v-if="previewOnly"
            width="20"
            height="20"
            viewBox="0 0 24 24"
            aria-hidden="true"
            fill="none"
            stroke="currentColor"
            stroke-width="2"
          >
            <path d="M9 4H4v5m11-5h5v5M4 15v5h5m11-5v5h-5" />
          </svg>
          <span v-else>Layar penuh</span>
        </button>
        <label
          v-if="canPreviewIdentity && !fullscreenActive"
          class="capture-camera-picker preview-framing"
        >
          Format
          <select
            v-model="framing"
            :disabled="starting || scanning"
            aria-label="Format kamera"
            @change="changeCamera"
          >
            <option value="auto">
              {{ autoStandard && cameraRatio < 1.5 ? 'Otomatis (4:3)' : 'Otomatis' }}
            </option>
            <option value="standard">4:3</option>
            <option value="wide">16:9</option>
          </select>
        </label>
        <label
          v-if="canPreviewIdentity && focusAvailable && !fullscreenActive"
          class="capture-camera-picker preview-framing"
        >
          <select
            v-model="useStableFocus"
            aria-label="Fokus kamera"
            :disabled="scanning || starting"
            @change="changeCamera"
          >
            <option :value="true">Fokus stabil</option>
            <option :value="false">Fokus otomatis</option>
          </select>
        </label>
        <label v-if="!kioskMode && showCameraPicker" class="capture-camera-picker">
          Kamera
          <select
            v-model="cameraId"
            :disabled="starting || scanning || (!automaticCamera && enabled)"
            data-testid="browser-camera-selector"
            aria-label="Pilih kamera"
            @change="changeCamera"
          >
            <option value="">Otomatis</option>
            <option
              v-for="(camera, index) in selectableCameras"
              :key="camera.deviceId"
              :value="camera.deviceId"
            >
              {{ camera.label || 'Kamera ' + (index + 1) }}
            </option>
          </select>
        </label>
      </div>
      <label v-if="!diagnosticOnly && !diagnosticMode && !kioskMode"
        ><input v-model="autoScan" type="checkbox" :disabled="scanning" /> Pindai otomatis satu
        peserta pada satu waktu</label
      >
    </div>
    <Teleport v-if="kioskMode" to="#web-kiosk-camera-controls">
      <label v-if="showCameraPicker" class="capture-camera-picker">
        Kamera
        <select
          v-model="cameraId"
          :disabled="starting || scanning || (!automaticCamera && enabled)"
          data-testid="browser-camera-selector"
          aria-label="Pilih kamera"
          @change="changeCamera"
        >
          <option value="">Otomatis</option>
          <option
            v-for="(camera, index) in selectableCameras"
            :key="camera.deviceId"
            :value="camera.deviceId"
          >
            {{ camera.label || 'Kamera ' + (index + 1) }}
          </option>
        </select>
      </label>
    </Teleport>
    <p v-if="error" class="capture-error" role="alert">{{ error }}</p>
    <div class="capture-workspace">
      <div class="capture-video" :style="{ '--camera-ratio': String(cameraRatio) }">
        <video
          ref="video"
          :class="{ mirrored: mirrorVideo }"
          autoplay
          muted
          playsinline
          aria-label="Tampilan kamera langsung"
          @resize="updateCameraRatio"
          @loadedmetadata="updateCameraRatio"
        ></video>
        <FaceOverlay
          v-if="enabled"
          class="capture-overlay"
          :faces="selection.overlay"
          :mirrored="mirrorVideo"
          :image-width="video?.videoWidth"
          :image-height="video?.videoHeight"
          fit="contain"
          :confirmed="receiptSuccess && continuousFace && faceCount === 1 && !scanning"
          :box-only="false"
        />
        <div
          v-if="previewOnly && blinkHint && !scanning"
          class="live-hint"
          :class="{ 'above-face': lowChin }"
          role="status"
        >
          {{ blinkHint }}
        </div>
        <div v-if="!enabled" class="camera-placeholder">
          {{ starting ? 'Menyiapkan kamera...' : 'Kamera belum aktif' }}
        </div>
        <div
          v-if="kioskMode && enabled && !diagnosticMode"
          class="live-hint"
          :class="{ confirmed: receiptSuccess, 'above-face': lowChin && !receiptSuccess }"
          aria-hidden="true"
        >
          <template v-if="scanning">{{
            capturePercent === null ? scanStage + '…' : 'Tahan posisi · ' + displayPercent + '%'
          }}</template>
          <template v-else-if="receiptSuccess"
            >✓ Sudah tercatat · {{ receipt?.student_name }}</template
          >
          <template v-else-if="unresolvedReceipt">Tunggu konfirmasi petugas</template>
          <template v-else-if="retryAt && !receipt">{{ notice }}</template>
          <template v-else-if="retryAt">{{
            faceCount > 1
              ? 'Satu orang saja'
              : faceCount === 0
                ? 'Arahkan wajah ke kamera'
                : cameraCue(receipt?.reason)
          }}</template>
          <template v-else>{{
            qualityHint && positionHint === 'Tahan posisi sebentar.' ? qualityHint : help
          }}</template>
        </div>
      </div>
      <aside class="capture-result" aria-live="polite" :class="{ success: receiptSuccess }">
        <div v-if="kioskMode" class="capture-session">
          <p class="eyebrow">{{ sessionId ? 'SESI PRESENSI AKTIF' : 'MENUNGGU SESI' }}</p>
          <h2>{{ kioskContext || 'Presensi Praktikum' }}</h2>
          <p v-if="kioskStats">{{ kioskStats }}</p>
        </div>
        <small
          v-if="qualityHint && !receiptSuccess && !scanning && !needsManualRetry && !previewReceipt"
          class="quality-cue"
          >{{ qualityHint }}</small
        >
        <p class="eyebrow">
          {{ enabled ? 'KAMERA AKTIF' : starting ? 'MENYIAPKAN KAMERA' : 'KAMERA NONAKTIF' }}
        </p>
        <div v-if="scanning" class="scan-meter">
          <span v-if="capturePercent !== null || displayPercent < 100"
            >Pengambilan gambar {{ displayPercent }}%</span
          >
          <progress
            v-if="capturePercent !== null || displayPercent < 100"
            :value="displayPercent"
            max="100"
            aria-label="Pengambilan gambar"
          ></progress>
          <template v-else
            ><span>Pengambilan gambar 100%</span><progress aria-label="Menunggu hasil"></progress
          ></template>
        </div>
        <template v-if="diagnosticMode && enabled">
          <h2 v-if="!previewOnly">
            {{
              kioskMode
                ? !sessionId
                  ? 'Menunggu sesi'
                  : !hasKioskGrant || kioskGrantInvalid
                    ? 'Aktivasi ulang diperlukan'
                    : capabilityLoading
                      ? 'Memeriksa kesiapan AI'
                      : !available
                        ? 'Presensi wajah belum aktif'
                        : 'Menyiapkan presensi'
                : 'Preview kamera'
            }}
          </h2>
          <p v-if="kioskMode && sessionId && (!hasKioskGrant || kioskGrantInvalid)">
            Pilih Ganti layar dan masukkan PIN laboratorium untuk mengaktifkan presensi.
          </p>
          <p
            v-else-if="kioskMode && sessionId && hasKioskGrant && !available && !capabilityLoading"
          >
            Pengenalan wajah belum siap. Hubungi petugas.
          </p>
          <p v-if="previewReceipt?.outcome !== 'verified' && !previewMessage">
            {{
              landmarks.state.value === 'ready'
                ? faceCount === 1
                  ? positionHint || 'Wajah terdeteksi.'
                  : faceCount > 1
                    ? 'Satu orang di depan kamera.'
                    : 'Posisikan wajah di tengah.'
                : 'Panduan wajah sedang disiapkan atau belum tersedia.'
            }}
          </p>
          <p v-if="publicPreview">
            Preview publik hanya mendeteksi wajah. Identitas tersedia di Preview Kamera petugas.
          </p>
          <div
            v-if="canPreviewIdentity"
            class="capture-identity-preview"
            data-testid="identity-preview-result"
          >
            <template v-if="previewReceipt?.outcome === 'verified'">
              <h2>Identitas terverifikasi</h2>
              <p class="student-name">{{ previewReceipt.student_name }}</p>
              <p>{{ previewReceipt.student_number }}</p>
              <p>{{ previewReceipt.class_names?.join(', ') }}</p>
              <small>Hasil pemeriksaan terakhir</small>
            </template>
            <p v-else-if="!identityPreviewReady && !capabilityLoading">
              Pengenalan identitas belum diaktifkan. Kamera tetap dapat diuji.
            </p>
            <p v-else-if="identityPreviewReady && !previewAgreed">
              Centang persetujuan untuk memeriksa identitas.
            </p>
            <template v-else>
              <p v-if="previewMessage && !blinkHint">
                {{
                  !scanning &&
                  previewReceipt?.outcome === 'retry' &&
                  positionHint &&
                  positionHint !== 'Tahan posisi sebentar.'
                    ? positionHint
                    : previewMessage
                }}
              </p>
              <p v-if="previewWait" class="st-table__muted" data-testid="identity-preview-wait">
                Coba lagi otomatis dalam {{ previewWait }} detik.
              </p>
              <button
                v-else-if="
                  previewMessage &&
                  !scanning &&
                  !previewReceipt &&
                  faceCount === 1 &&
                  previewAgreed &&
                  !previewRetryAt
                "
                type="button"
                @click="retryIdentityPreview"
              >
                Coba lagi
              </button>
            </template>
          </div>
          <p
            data-testid="browser-landmark-status"
            :class="{ 'capture-sr-only': automaticCamera && landmarks.state.value === 'ready' }"
            :data-frame-ready="landmarks.frameSize.value.width > 0"
          >
            Landmark:
            {{
              landmarks.state.value === 'ready'
                ? 'siap'
                : landmarks.state.value === 'unavailable'
                  ? 'belum tersedia'
                  : 'sedang dimuat'
            }}.
          </p>
          <button
            v-if="enabled && landmarks.state.value === 'unavailable'"
            type="button"
            class="st-btn st-btn--secondary"
            @click="landmarks.retry()"
          >
            Muat ulang panduan wajah
          </button>
        </template>
        <template v-else-if="receiptSuccess && receipt">
          <h2>
            {{ receipt.outcome === 'recorded' ? 'Presensi berhasil' : 'Sudah melakukan presensi' }}
          </h2>
          <p class="student-name">{{ receipt.student_name }}</p>
          <p>{{ receipt.student_number }}</p>
          <strong>{{ receipt.status === 'late' ? 'Terlambat' : 'Tepat waktu' }}</strong>
          <p>{{ receiptTime }} WIB</p>
          <small v-if="scanDuration"
            >Dikonfirmasi dalam {{ scanDuration }} detik sejak wajah terdeteksi · Pemindaian
            terakhir {{ confirmationSeconds }} detik</small
          >
          <small v-else>Dikonfirmasi dalam {{ confirmationSeconds }} detik sejak pemindaian</small>
        </template>
        <template v-else>
          <h2>{{ scanning ? scanStage : receipt || unresolvedReceipt ? notice : help }}</h2>
          <progress
            v-if="enabled && !scanning && landmarks.state.value === 'loading'"
            class="model-loading"
            aria-label="Menyiapkan deteksi wajah"
          ></progress>
          <button
            v-if="enabled && !scanning && landmarks.state.value === 'unavailable'"
            type="button"
            @click="landmarks.retry()"
          >
            Muat ulang panduan wajah
          </button>
          <small v-if="!scanning && receipt && scanDuration"
            >Hasil diterima dalam {{ scanDuration }} detik sejak wajah terdeteksi</small
          >
          <p
            v-if="
              starting ||
              scanning ||
              (!kioskMode && !receipt && !unresolvedReceipt && enabled && help !== notice)
            "
          >
            {{ notice }}
          </p>
          <p v-else-if="!enabled && !starting && !error">
            {{
              diagnosticOnly
                ? automaticCamera
                  ? 'Izinkan kamera di browser jika diminta.'
                  : 'Tekan Uji kamera saja untuk memulai kembali.'
                : 'Aktifkan kamera secara manual untuk melanjutkan.'
            }}
          </p>
        </template>
        <button
          v-if="
            enabled &&
            !diagnosticMode &&
            !needsManualRetry &&
            !unresolvedReceipt &&
            !kioskMode &&
            !autoScan &&
            !retryPending &&
            landmarks.state.value === 'ready'
          "
          type="button"
          :disabled="scanning || !armed || (landmarks.state.value === 'ready' && faceCount !== 1)"
          @click="armOnce"
        >
          Pindai peserta
        </button>
        <button
          v-if="
            enabled &&
            !diagnosticMode &&
            !scanning &&
            needsManualRetry &&
            !unresolvedReceipt &&
            ((!armed && !retryAt) || landmarks.state.value !== 'ready')
          "
          type="button"
          :disabled="landmarks.state.value !== 'ready' || faceCount !== 1"
          @click="retryCapture"
        >
          Coba lagi
        </button>
        <button
          v-if="
            enabled &&
            !diagnosticMode &&
            !scanning &&
            !armed &&
            waitingForNextParticipant &&
            !unresolvedReceipt &&
            landmarks.state.value !== 'ready'
          "
          type="button"
          @click="prepareNextParticipant"
        >
          Siapkan peserta berikutnya
        </button>
        <p v-if="!kioskMode" class="capture-note">
          {{
            canPreviewIdentity && identityPreviewReady
              ? 'Tidak perlu membuka sesi. Tidak mencatat presensi.'
              : diagnosticOnly || diagnosticMode
                ? 'Tidak mencatat presensi.'
                : 'Hasil presensi dikonfirmasi oleh server.'
          }}
        </p>
      </aside>
    </div>
  </section>
</template>

<style scoped>
.capture-page {
  box-sizing: border-box;
  min-width: 0;
  max-width: 100%;
  grid-template-columns: minmax(0, 1fr);
  display: grid;
  gap: 1rem;
  color: #14243a;
  background: #f7f9fc;
  padding: 1rem;
  border-radius: 14px;
}
.capture-header {
  display: flex;
  justify-content: space-between;
  gap: 1rem;
  flex-wrap: wrap;
  align-items: flex-start;
}
.capture-header h1 {
  margin: 0.25rem 0;
  font-size: clamp(1.4rem, 3vw, 2rem);
}
.capture-header p {
  margin: 0.25rem 0;
}
.eyebrow {
  font-size: 0.75rem;
  font-weight: 700;
  letter-spacing: 0.08em;
  color: #52667e;
}
.capture-controls {
  min-width: 0;
  grid-template-columns: minmax(0, 1fr);
  display: grid;
  gap: 0.75rem;
  background: white;
  padding: 1rem;
  border: 1px solid #d8e2ef;
  border-radius: 12px;
}
.capture-buttons {
  display: flex;
  gap: 0.5rem;
  flex-wrap: wrap;
  align-items: center;
}
button {
  background: #2155b5;
  color: white;
  padding: 0.7rem 1rem;
  border: 0;
  border-radius: 8px;
  font: inherit;
  cursor: pointer;
}
button:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}
select {
  max-width: 18rem;
  padding: 0.5rem;
}
.capture-workspace {
  min-width: 0;
  display: grid;
  grid-template-columns: minmax(0, 2fr) minmax(14rem, 1fr);
  gap: 1rem;
}
.capture-video {
  min-width: 0;
  width: 100%;
  min-height: 220px;
  position: relative;
  background: #111d2e;
  border-radius: 12px;
  overflow: hidden;
  aspect-ratio: var(--camera-ratio, 4 / 3);
  align-self: start;
  max-height: 64dvh;
}
video {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  object-fit: contain;
  display: block;
}
video.mirrored {
  transform: scaleX(-1);
}
.capture-overlay {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  pointer-events: none;
}
.live-hint {
  position: absolute;
  z-index: 2;
  inset: auto 0.75rem 0.75rem;
  padding: 0.65rem 0.85rem;
  text-align: center;
  background: rgb(8 24 43 / 88%);
  border-radius: 0.75rem;
  color: white;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  pointer-events: none;
}
.live-hint.above-face {
  inset-block: 0.75rem auto;
}
@media (min-width: 761px) {
  .capture-page--kiosk .live-hint:not(.confirmed) {
    display: none;
  }
}
.camera-placeholder {
  position: absolute;
  inset: 0;
  display: grid;
  place-items: center;
  color: #c2d1e6;
}
.preview-permission {
  display: flex;
  gap: 0.6rem;
  align-items: center;
  cursor: pointer;
}
.scan-meter {
  display: grid;
  width: 100%;
  gap: 0.4rem;
  font-size: 0.85rem;
  font-variant-numeric: tabular-nums;
}
.scan-meter progress {
  width: 100%;
  height: 0.65rem;
  accent-color: #00846e;
}
.capture-page--kiosk .scan-meter progress {
  accent-color: #54e2bb;
}
.capture-result {
  min-width: 0;
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  justify-content: center;
  gap: 0.6rem;
  background: white;
  border: 1px solid #d8e2ef;
  border-radius: 12px;
  padding: 1.25rem;
  overflow-wrap: anywhere;
}
.capture-result.success {
  border: 2px solid #16834f;
}
.capture-result.success h2,
.capture-result.success strong {
  color: #12643d;
}
.capture-result h2,
.capture-result p {
  margin: 0;
}
.student-name {
  font-weight: 700;
  font-size: 1.3rem;
}
.capture-note {
  color: #52667e;
  font-size: 0.85rem;
}
.capture-error {
  color: #9b2525;
  background: #fff0f0;
  padding: 0.75rem;
  border-radius: 8px;
}
.capture-page:fullscreen {
  display: flex;
  flex-direction: column;
  box-sizing: border-box;
  width: 100vw;
  height: 100dvh;
  max-width: none;
  overflow: hidden;
  border-radius: 0;
  padding: 3.5rem 1rem 1rem;
}
.capture-page:fullscreen .capture-workspace,
.capture-page--kiosk .capture-workspace {
  flex: 1;
  min-height: 0;
}
.capture-page:fullscreen .capture-video,
.capture-page--kiosk .capture-video {
  aspect-ratio: auto;
  max-height: none;
  min-height: 0;
  height: 100%;
}
.capture-page--kiosk {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
}
.capture-fullscreen-close {
  position: absolute;
  top: 12px;
  right: 16px;
  z-index: 10;
  display: grid;
  place-items: center;
  width: 40px;
  height: 40px;
  padding: 0;
  font-size: 1.65rem;
  line-height: 1;
  background: #e2e8f0;
  color: #14243a;
}
.capture-camera-picker {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  min-width: 0;
  font-size: 0.875rem;
}
.capture-camera-picker select {
  border: 1px solid #cbd5e1;
  border-radius: 8px;
  background: white;
  color: #14243a;
  padding: 0.55rem 0.7rem;
  max-width: min(16rem, 100%);
}
.capture-sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  overflow: hidden;
  clip-path: inset(50%);
  white-space: nowrap;
}
@media (max-width: 760px) {
  .capture-page:fullscreen {
    overflow: auto;
  }
  .capture-page:fullscreen .capture-workspace,
  .capture-page--kiosk .capture-workspace {
    flex: none;
  }
  .capture-page:fullscreen .capture-video,
  .capture-page--kiosk .capture-video {
    aspect-ratio: var(--camera-ratio, 4 / 3);
    align-self: start;
    max-height: 64dvh;
    height: auto;
  }
}
@media (max-width: 760px) {
  .capture-workspace {
    grid-template-columns: minmax(0, 1fr);
  }
  .capture-page {
    padding: 0.5rem;
  }
}
.capture-session {
  display: grid;
  gap: 0.4rem;
  width: 100%;
  border-bottom: 1px solid currentColor;
  padding-bottom: 1rem;
  margin-bottom: 0.5rem;
}
.capture-session h2 {
  font-size: 1rem;
}
.capture-page--kiosk {
  background: transparent;
  color: #f1f5f9;
  padding: 0;
}
.capture-page--kiosk .capture-controls,
.capture-page--kiosk .capture-result {
  background: #142c43;
  border-color: #284158;
  color: #f1f5f9;
}
.capture-page--kiosk .eyebrow {
  color: #b6cbdc;
}
.capture-page--kiosk .capture-result.success h2,
.capture-page--kiosk .capture-result.success strong {
  color: #8fe8b4;
}
.capture-page--kiosk .capture-result a {
  color: #bce8ff;
}
.capture-page--kiosk button {
  background: #d9f2eb;
  color: #123c3c;
}
.capture-buttons label {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  min-width: 0;
}
.capture-buttons select {
  min-width: 0;
  max-width: min(16rem, 100%);
}
@media (max-width: 420px) {
  .capture-buttons label {
    width: 100%;
  }
  .capture-buttons select {
    flex: 1;
  }
}
.capture-identity-preview {
  display: grid;
  gap: 0.35rem;
  padding: 0.75rem 0;
  border-top: 1px solid #cbd5e1;
}
.capture-identity-preview > * {
  margin: 0;
}

.live-hint.confirmed {
  inset: 12px auto auto 50%;
  transform: translateX(-50%);
  width: max-content;
  max-width: 94%;
  color: #effff7;
  background: #04643e;
  border: 1px solid #74f7aa;
  border-radius: 24px;
}
.capture-page--preview {
  display: flex;
  flex-direction: column;
  height: calc(100dvh - 128px);
  gap: 10px;
}
.capture-page--preview .capture-header p {
  display: none;
}
.capture-page--preview .capture-header {
  align-items: center;
}
.capture-page--preview .capture-controls {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  padding: 8px;
}
.capture-page--preview .capture-buttons {
  flex-wrap: nowrap;
}
.capture-page--preview .capture-workspace,
.capture-page--kiosk .capture-workspace {
  flex: 1;
  min-height: 0;
  grid-template-rows: minmax(0, 1fr);
}
.capture-page--preview .capture-video,
.capture-page--kiosk .capture-video {
  height: 100%;
  min-height: 0;
  max-height: none;
  aspect-ratio: auto;
}
.capture-page--preview:fullscreen {
  height: 100dvh;
}
.capture-page--preview .preview-permission input {
  width: 20px;
  height: 20px;
  accent-color: #00775c;
}
.capture-page--preview .capture-result {
  background: white;
}
.capture-page--preview .capture-result h2 {
  font-size: 1.1rem;
}
.capture-page--preview .capture-identity-preview {
  padding: 6px 0;
}
@media (max-width: 760px), (max-height: 520px) {
  .capture-page--preview .capture-buttons .preview-framing {
    display: none;
  }
  .capture-page--preview {
    height: calc(100dvh - 80px);
    gap: 6px;
    padding: 4px;
  }
  .capture-page--preview:fullscreen {
    height: 100dvh;
    padding-top: 52px;
  }
  .capture-page--preview .capture-header h1 {
    font-size: 1rem;
  }
  .capture-page--preview .capture-header {
    gap: 4px;
    font-size: 12px;
  }
  .capture-page--preview .capture-buttons {
    width: auto;
    font-size: 12px;
  }
  .capture-page--preview .capture-controls {
    gap: 4px;
    font-size: 13px;
    padding: 5px;
  }
  .capture-page--preview .capture-buttons button {
    flex: none;
    padding: 8px 10px;
  }
  .capture-page--preview .capture-buttons label {
    flex: 1;
  }
  .capture-page--preview .capture-buttons select {
    max-width: 42vw;
    padding: 6px;
  }
  .capture-page--preview .capture-workspace,
  .capture-page--kiosk .capture-workspace {
    gap: 6px;
    grid-template-rows: minmax(0, 1fr) clamp(184px, 26dvh, 216px);
    grid-template-columns: minmax(0, 1fr);
  }
  .capture-page--preview .capture-result,
  .capture-page--kiosk .capture-result {
    min-height: 0;
    overflow-y: auto;
    justify-content: safe center;
    padding: 8px 12px;
    gap: 3px;
    font-size: 13px;
    line-height: 1.35;
  }
  .capture-page--preview .capture-result h2,
  .capture-page--kiosk .capture-result h2 {
    font-size: 15px;
    line-height: 1.3;
  }
  .capture-page--kiosk .capture-session {
    gap: 2px;
    margin: 0;
    padding-bottom: 5px;
  }
  .capture-page--kiosk .capture-session h2 {
    font-size: 13px;
  }
  .capture-page--kiosk .capture-result > .eyebrow {
    font-size: 10px;
    letter-spacing: 0.1em;
  }
  .capture-page--kiosk .capture-session .eyebrow {
    display: none;
  }
  .capture-page--kiosk .capture-result.success {
    display: flex;
    flex-flow: row wrap;
    align-items: center;
    justify-content: flex-start;
    column-gap: 10px;
  }
  .capture-page--kiosk .capture-result.success h2 {
    font-size: 14px;
  }
  .capture-page--preview .capture-identity-preview {
    display: flex;
    flex-wrap: wrap;
    gap: 4px 10px;
  }
  .capture-page--preview .capture-identity-preview h2 {
    width: 100%;
  }
  .capture-page--preview .capture-identity-preview small {
    display: none;
  }
}
@media (max-height: 520px) and (orientation: landscape) {
  .capture-page--preview .capture-workspace,
  .capture-page--kiosk .capture-workspace {
    grid-template-columns: minmax(0, 1fr) minmax(210px, 38%);
    grid-template-rows: minmax(0, 1fr);
  }
  .capture-page--preview .capture-header {
    display: none;
  }
  .capture-page--preview .capture-controls {
    flex-wrap: nowrap;
  }
  .capture-page--preview .capture-buttons {
    width: auto;
  }
  .capture-page--preview .capture-buttons select {
    max-width: 20vw;
  }
}
.capture-page.capture-page--public {
  height: 100dvh;
}
:global(.app-shell__main:has(.capture-page--preview)) {
  padding: 8px;
  min-height: 0;
}
:global(body:has(.capture-page--preview)),
:global(#app:has(.capture-page--preview)),
:global(.app-shell:has(.capture-page--preview)),
:global(.app-shell__workspace:has(.capture-page--preview)) {
  min-height: 100dvh;
}

.capture-page--preview .capture-buttons button[data-testid='browser-fullscreen-open'] {
  display: grid;
  place-items: center;
  width: 40px;
  height: 40px;
  padding: 0;
  border-radius: 12px;
}
.capture-page--preview .capture-controls {
  gap: 6px;
}
.capture-page--preview .preview-permission {
  flex: 1;
  min-width: 12rem;
  line-height: 1.25;
}
.capture-page--preview .preview-permission input {
  flex: none;
}
.capture-page--preview .capture-buttons:has(select) {
  flex-wrap: nowrap;
}
.capture-page--preview .capture-identity-preview:has(.student-name) {
  color: #075e49;
}
.capture-page--preview .capture-identity-preview .student-name {
  width: 100%;
}
.capture-page--kiosk .capture-result.success {
  align-content: center;
}
.model-loading {
  width: 100%;
  height: 6px;
  accent-color: #5adfb7;
}
</style>
