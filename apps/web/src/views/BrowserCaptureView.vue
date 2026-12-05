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
  type CaptureLease,
  type CaptureReceipt,
} from '../api/browserCapture'
import { captureFrameBurst, delay, ensureCaptureEligible } from '../utils/browserCaptureFrames'
import { retryExplicitBusy } from '../utils/browserCaptureRetry'

const props = defineProps<{ previewOnly?: boolean; publicPreview?: boolean }>()
const route = useRoute()
const auth = useAuthStore()
const sessionId = computed(() => String(route.params.sessionId ?? ''))
const video = ref<HTMLVideoElement | null>(null)
const station = ref<HTMLElement | null>(null)
const stream = shallowRef<MediaStream | null>(null)
const lease = shallowRef<CaptureLease | null>(null)
const enabled = ref(false)
const agreed = ref(false)
const diagnosticMode = ref(false)
const diagnosticOnly = computed(() => props.previewOnly || route.name === 'browser-camera-test')
const needsManualRetry = ref(false)
let retryInterrupted = false
const starting = ref(false)
// A native permission dialog can briefly hide the document on mobile.
let awaitingCameraPermission = false
const scanning = ref(false)
const available = ref(false)
const cameras = ref<MediaDeviceInfo[]>([])
const cameraId = ref('')
const error = ref('')
const notice = ref('Aktifkan kamera untuk memulai.')
const receipt = shallowRef<CaptureReceipt | null>(null)
const autoScan = ref(true)
const armed = ref(true)
const stable = ref(0)
const absent = ref(0)
// The worker already bounds its rate and keeps a single frame in flight.
// Use the shared visual budget rather than forcing four landmark updates per second.
const landmarks = useFaceLandmarks(video, enabled)
let generation = 0
let controller = new AbortController()
let renewTimer: ReturnType<typeof setInterval> | undefined
let receiptTimer: ReturnType<typeof setTimeout> | undefined
let mounted = true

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
const faceCount = computed(() => landmarks.faces.value.length)
const help = computed(() =>
  scanning.value
    ? 'Sedang memverifikasi di server...'
    : starting.value
      ? 'Membuka kamera...'
      : !enabled.value
        ? notice.value
        : landmarks.state.value !== 'ready'
          ? 'Panduan wajah belum tersedia. Pindai secara manual.'
          : faceCount.value > 1
            ? 'Pastikan hanya satu peserta berada di depan kamera.'
            : !armed.value
              ? 'Peserta berikutnya: kosongkan area kamera terlebih dahulu.'
              : faceCount.value === 0
                ? 'Arahkan satu wajah ke kamera.'
                : 'Posisikan wajah di tengah dan tahan sebentar.',
)

function message(err: unknown) {
  if (err instanceof ApiError) return err.message
  if (err instanceof DOMException && err.name === 'NotAllowedError')
    return 'Izin kamera ditolak. Izinkan kamera di pengaturan browser.'
  if (err instanceof DOMException && err.name === 'NotReadableError')
    return 'Kamera sedang digunakan atau tidak dapat diakses.'
  return err instanceof Error ? err.message : 'Terjadi kendala pada kamera.'
}

async function stop(text = 'Kamera dihentikan.') {
  generation++
  controller.abort()
  controller = new AbortController()
  if (renewTimer) clearInterval(renewTimer)
  if (receiptTimer) clearTimeout(receiptTimer)
  renewTimer = undefined
  receiptTimer = undefined
  const previous = lease.value
  lease.value = null
  enabled.value = false
  diagnosticMode.value = false
  needsManualRetry.value = false
  scanning.value = false
  starting.value = false
  awaitingCameraPermission = false
  stream.value?.getTracks().forEach((track) => track.stop())
  stream.value = null
  if (video.value) video.value.srcObject = null
  receipt.value = null
  armed.value = true
  stable.value = 0
  absent.value = 0
  notice.value = text
  if (previous) {
    try {
      await closeCaptureLease(previous.id)
    } catch {
      /* expiry is the safety fallback */
    }
  }
}

async function renew(active: number) {
  if (active !== generation || !lease.value) return
  try {
    const next = await renewCaptureLease(lease.value.id, controller.signal)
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
    (!localTest && (!available.value || !agreed.value || diagnosticOnly.value)) ||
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
  try {
    const selected = cameraId.value
    const media = await navigator.mediaDevices.getUserMedia({
      audio: false,
      video: {
        width: { ideal: 960 },
        height: { ideal: 720 },
        frameRate: { ideal: 30, max: 30 },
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
    if (!video.value) throw new Error('Elemen video belum siap.')
    video.value.srcObject = media
    await video.value.play()
    if (active !== generation) return
    if (document.hidden) {
      await stop('Kamera dihentikan untuk menjaga privasi.')
      return
    }
    if (!localTest) {
      const opened = await openCaptureLease(sessionId.value, signal)
      if (!mounted || active !== generation) {
        void closeCaptureLease(opened.id).catch(() => undefined)
        return
      }
      lease.value = opened
    }
    // The camera selector is optional. Some mobile browsers reject device
    // enumeration despite having granted a working stream.
    try {
      const devices = await navigator.mediaDevices.enumerateDevices()
      if (active === generation)
        cameras.value = devices.filter((device) => device.kind === 'videoinput')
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
          if (active === generation) void stop('Kamera terputus. Aktifkan kembali secara manual.')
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
): Promise<CaptureReceipt> {
  for (let index = 0; index < 12; index++) {
    signal.throwIfAborted()
    try {
      const result = await getCaptureReceipt(leaseId, attemptId, signal)
      if (result.outcome !== 'checking') return result
    } catch (err) {
      if (err instanceof ApiError && ![0, 404, 503].includes(err.status)) throw err
      signal.throwIfAborted()
    }
    await delay(500, signal)
  }
  throw new Error('Hasil belum terkonfirmasi. Periksa catatan sesi sebelum memindai ulang.')
}

async function scan() {
  const current = lease.value
  if (
    !enabled.value ||
    diagnosticMode.value ||
    scanning.value ||
    !armed.value ||
    !current ||
    !video.value ||
    document.hidden
  )
    return
  if (landmarks.state.value === 'ready' && faceCount.value !== 1) return
  const active = generation
  const signal = controller.signal
  let receiptUnresolved = false
  scanning.value = true
  retryInterrupted = false
  const requiresLocalGuidance = landmarks.state.value === 'ready'
  const eligible = () =>
    active === generation &&
    enabled.value &&
    lease.value?.id === current.id &&
    !document.hidden &&
    (!requiresLocalGuidance ||
      (!retryInterrupted && landmarks.state.value === 'ready' && faceCount.value === 1))
  needsManualRetry.value = false
  armed.value = false
  error.value = ''
  receipt.value = null
  if (receiptTimer) clearTimeout(receiptTimer)
  try {
    const result = await retryExplicitBusy(
      async () => {
        const attempt = crypto.randomUUID()
        if (!video.value) throw new Error('Kamera tidak tersedia.')
        const bytes = await captureFrameBurst(
          video.value,
          current.frames_per_attempt ?? 5,
          signal,
          eligible,
        )
        ensureCaptureEligible(signal, eligible)
        let result: CaptureReceipt
        try {
          receiptUnresolved = true
          result = await sendCaptureAttempt(current.id, attempt, bytes, signal)
        } catch (err) {
          signal.throwIfAborted()
          if (!(err instanceof ApiError) || ![0, 502, 503, 504].includes(err.status)) throw err
          result = await resolveReceipt(current.id, attempt, signal)
        }
        if (result.outcome === 'checking')
          result = await resolveReceipt(current.id, attempt, signal)
        receiptUnresolved = false
        return result
      },
      signal,
      () =>
        active === generation &&
        enabled.value &&
        lease.value?.id === current.id &&
        !document.hidden &&
        !retryInterrupted &&
        landmarks.state.value === 'ready' &&
        faceCount.value === 1,
      () => {
        notice.value = 'Server sibuk. Menunggu sebentar untuk mencoba ulang.'
      },
    )
    if (active !== generation) return
    receipt.value = result
    needsManualRetry.value = result.outcome === 'busy'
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
            ? 'Wajah belum terverifikasi. Atur posisi dan coba lagi.'
            : 'Hasil presensi terkonfirmasi.'
    receiptTimer = setTimeout(() => {
      if (active === generation) receipt.value = null
    }, 4500)
  } catch (err) {
    if (active === generation) {
      error.value = message(err)
      // Re-arm only if no unresolved submission could have committed attendance.
      needsManualRetry.value = !receiptUnresolved
      if (err instanceof ApiError && [401, 403, 409].includes(err.status))
        await stop('Izin kamera atau sesi tidak aktif.')
    }
  } finally {
    if (active === generation) {
      scanning.value = false
      stable.value = 0
    }
  }
}

watch(landmarks.faces, () => {
  if (scanning.value && faceCount.value !== 1) retryInterrupted = true
  if (!enabled.value || diagnosticMode.value || scanning.value || landmarks.state.value !== 'ready')
    return
  if (faceCount.value === 0) {
    stable.value = 0
    absent.value++
    if (absent.value >= 2) {
      armed.value = true
      needsManualRetry.value = false
    }
  } else {
    absent.value = 0
    stable.value = faceCount.value === 1 ? stable.value + 1 : 0
    if (autoScan.value && armed.value && stable.value >= 2) void scan()
  }
})
watch(agreed, (value) => {
  if (!value) void stop('Persetujuan dibatalkan.')
})
watch(sessionId, () => {
  void stop('Sesi berubah. Aktifkan kembali secara manual.')
})
watch(
  () => auth.account?.id,
  () => {
    void stop('Akun berubah. Aktifkan kembali secara manual.')
  },
)
function visibilityChanged() {
  if (!document.hidden) return
  // Idle tab changes must not replace the initial guidance. While the
  // permission request is pending there are no owned tracks or leases;
  // the resolution handler discards any stream returned while hidden.
  if (awaitingCameraPermission && !stream.value && !lease.value) return
  if (!starting.value && !enabled.value && !stream.value && !lease.value) return
  void stop('Kamera dihentikan untuk menjaga privasi.')
}

function pageHidden() {
  // A navigation or BFCache transition cancels even a pending permission
  // request. The generation guard releases late streams on resolution.
  if (starting.value || enabled.value || stream.value || lease.value)
    void stop('Kamera dihentikan untuk menjaga privasi.')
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
  available.value = false
  const active = generation
  try {
    if (diagnosticOnly.value) return
    const capabilities = await getCaptureCapabilities()
    if (!mounted || active !== generation || diagnosticOnly.value) return
    available.value = capabilities.enabled
    if (!available.value) notice.value = 'Profil AI Web Central belum aktif atau belum disetujui.'
  } catch (err) {
    if (mounted && active === generation) error.value = message(err)
  }
}
onMounted(() => {
  document.addEventListener('visibilitychange', visibilityChanged)
  window.addEventListener('pagehide', pageHidden)
  void refreshCapabilities()
})
watch(diagnosticOnly, () => {
  void refreshCapabilities()
})
onBeforeUnmount(() => {
  mounted = false
  document.removeEventListener('visibilitychange', visibilityChanged)
  window.removeEventListener('pagehide', pageHidden)
  void stop()
})
</script>

<template>
  <section ref="station" class="capture-page">
    <header class="capture-header">
      <div>
        <p class="eyebrow">AI WEB CENTRAL</p>
        <h1>{{ diagnosticOnly ? 'Uji kamera browser' : 'Presensi kamera browser' }}</h1>
        <p>
          {{
            diagnosticOnly
              ? 'Periksa kamera dan landmark di perangkat ini tanpa mengirim gambar atau mencatat presensi.'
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
    <div class="capture-controls">
      <label v-if="!diagnosticOnly"
        ><input v-model="agreed" type="checkbox" /> Saya memastikan penggunaan biometrik telah
        disetujui dan pemindaian diawasi.</label
      >
      <div class="capture-buttons">
        <button
          v-if="!diagnosticOnly"
          type="button"
          :disabled="!available || !agreed || starting || enabled"
          @click="start(false)"
        >
          {{ starting ? 'Membuka kamera...' : 'Aktifkan kamera' }}
        </button>
        <button type="button" :disabled="starting || enabled" @click="start(true)">
          {{ starting && diagnosticMode ? 'Membuka kamera...' : 'Uji kamera saja' }}
        </button>
        <button type="button" :disabled="!enabled && !starting" @click="stop()">Hentikan</button>
        <button type="button" @click="fullscreen">Layar penuh</button>
        <label v-if="cameras.length > 1"
          >Kamera
          <select v-model="cameraId" :disabled="enabled || starting">
            <option value="">Otomatis</option>
            <option
              v-for="(camera, index) in cameras"
              :key="camera.deviceId"
              :value="camera.deviceId"
            >
              {{ camera.label || 'Kamera ' + (index + 1) }}
            </option>
          </select>
        </label>
      </div>
      <label v-if="!diagnosticOnly && !diagnosticMode"
        ><input v-model="autoScan" type="checkbox" :disabled="scanning" /> Pindai otomatis satu
        peserta pada satu waktu</label
      >
    </div>
    <p v-if="error" class="capture-error" role="alert">{{ error }}</p>
    <div class="capture-workspace">
      <div class="capture-video">
        <video ref="video" autoplay muted playsinline aria-label="Tampilan kamera langsung"></video>
        <FaceOverlay
          v-if="enabled"
          class="capture-overlay"
          :faces="landmarks.faces.value"
          :image-width="video?.videoWidth"
          :image-height="video?.videoHeight"
          fit="contain"
          :box-only="false"
        />
        <div v-if="!enabled" class="camera-placeholder">
          {{ starting ? 'Menyiapkan kamera...' : 'Kamera belum aktif' }}
        </div>
      </div>
      <aside class="capture-result" aria-live="polite" :class="{ success: receiptSuccess }">
        <p class="eyebrow">
          {{ enabled ? 'KAMERA AKTIF' : starting ? 'MENYIAPKAN KAMERA' : 'KAMERA NONAKTIF' }}
        </p>
        <template v-if="diagnosticMode && enabled">
          <h2>Uji kamera lokal</h2>
          <p>
            {{
              landmarks.state.value === 'ready'
                ? faceCount + ' wajah terdeteksi secara lokal.'
                : 'Panduan wajah sedang disiapkan atau belum tersedia.'
            }}
          </p>
          <p
            data-testid="browser-landmark-status"
            :data-frame-ready="landmarks.frameSize.value.width > 0"
          >
            Landmark:
            {{
              landmarks.state.value === 'ready'
                ? 'siap'
                : landmarks.state.value === 'unavailable'
                  ? 'belum tersedia'
                  : 'sedang dimuat'
            }}. Tidak mencatat presensi.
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
        </template>
        <template v-else>
          <h2>{{ scanning ? 'Memverifikasi' : receipt ? notice : help }}</h2>
          <p v-if="starting || scanning || (!receipt && enabled && help !== notice)">
            {{ notice }}
          </p>
          <p v-else-if="!enabled && !starting && !error">
            {{
              diagnosticOnly
                ? 'Tekan Uji kamera saja untuk memulai kembali.'
                : 'Aktifkan kamera secara manual untuk melanjutkan.'
            }}
          </p>
        </template>
        <button
          v-if="enabled && !diagnosticMode"
          type="button"
          :disabled="scanning || !armed || (landmarks.state.value === 'ready' && faceCount !== 1)"
          @click="scan"
        >
          Pindai peserta
        </button>
        <button
          v-if="
            enabled &&
            !diagnosticMode &&
            !scanning &&
            !armed &&
            (landmarks.state.value !== 'ready' || needsManualRetry)
          "
          type="button"
          @click="armed = true"
        >
          Siapkan peserta berikutnya
        </button>
        <p class="capture-note">
          {{
            diagnosticOnly || diagnosticMode
              ? 'Uji lokal: gambar tetap di perangkat ini. Tidak ada foto yang dikirim dan tidak ada presensi yang dicatat.'
              : 'Video lokal tidak direkam. Hanya frame terbatas dikirim untuk verifikasi; hasil berhasil harus dikonfirmasi oleh server.'
          }}
        </p>
      </aside>
    </div>
  </section>
</template>

<style scoped>
.capture-page {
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
  display: grid;
  grid-template-columns: minmax(0, 2fr) minmax(14rem, 1fr);
  gap: 1rem;
}
.capture-video {
  min-height: 220px;
  position: relative;
  background: #111d2e;
  border-radius: 12px;
  overflow: hidden;
  aspect-ratio: 4/3;
}
video {
  width: 100%;
  height: 100%;
  object-fit: contain;
  display: block;
}
.capture-overlay {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  pointer-events: none;
}
.camera-placeholder {
  position: absolute;
  inset: 0;
  display: grid;
  place-items: center;
  color: #c2d1e6;
}
.capture-result {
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
  overflow: auto;
  border-radius: 0;
  padding: 1.5rem;
}
@media (max-width: 760px) {
  .capture-workspace {
    grid-template-columns: 1fr;
  }
  .capture-page {
    padding: 0.5rem;
  }
}
</style>
