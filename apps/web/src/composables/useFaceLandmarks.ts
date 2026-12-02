import { onBeforeUnmount, onMounted, ref, shallowRef, watch, type Ref } from 'vue'
import type { OverlayFace } from '../components/FaceOverlay.vue'
import { FACE_MESH_TARGET_FPS, getFaceMeshInputSize } from '../utils/faceMeshPerformance'

// Diagnostic UI only. A stalled browser worker must not retain old annotations.
const INITIALIZE_TIMEOUT_MS = 30_000
const FRAME_TIMEOUT_MS = 2_000
const FRAME_INTERVAL_MS = 1000 / FACE_MESH_TARGET_FPS

type WorkerResponse =
  | { type: 'ready'; delegate: 'GPU' | 'CPU' }
  | {
      type: 'result'
      faces: OverlayFace[]
      width: number
      height: number
      inferenceMs: number
      delegate: 'GPU' | 'CPU'
    }
  | { type: 'error'; message: string }

export type LandmarkSource = HTMLImageElement | HTMLVideoElement

export function getSourceFrame(source: LandmarkSource): {
  ready: boolean
  width: number
  height: number
} {
  if ('videoWidth' in source) {
    return {
      ready: source.readyState >= 2,
      width: source.videoWidth,
      height: source.videoHeight,
    }
  }
  // MJPEG <img> elements keep their request open while frames arrive, so
  // `complete` may remain false even though the browser has decoded frames.
  // Intrinsic dimensions are set once a usable image frame is available.
  const width = source.naturalWidth
  const height = source.naturalHeight
  return { ready: width > 0 && height > 0, width, height }
}

export function useFaceLandmarks<TSource extends LandmarkSource>(
  image: Ref<TSource | null>,
  enabled: Readonly<Ref<boolean>>,
  options: { frameIntervalMs?: number } = {},
) {
  const frameIntervalMs = Math.max(FRAME_INTERVAL_MS, options.frameIntervalMs ?? 0)
  const faces = shallowRef<OverlayFace[]>([])
  const state = ref<'idle' | 'loading' | 'ready' | 'unavailable'>('idle')
  const fps = ref<number | null>(null)
  const frameSize = ref({ width: 0, height: 0 })
  const delegate = ref<'GPU' | 'CPU' | null>(null)
  const errorMessage = ref<string | null>(null)
  let worker: Worker | null = null
  let workerSource: LandmarkSource | null = null
  let frameTimer: ReturnType<typeof setTimeout> | undefined
  let watchdog: ReturnType<typeof setTimeout> | undefined
  let frameInFlight = false
  let frameStartedAt = 0
  let generation = 0
  let resultTimes: number[] = []

  function clearWatchdog(): void {
    clearTimeout(watchdog)
    watchdog = undefined
  }

  function clearOverlay(): void {
    resultTimes = []
    faces.value = []
    fps.value = null
    frameSize.value = { width: 0, height: 0 }
  }

  function stop(): void {
    generation += 1
    clearTimeout(frameTimer)
    frameTimer = undefined
    clearWatchdog()
    worker?.terminate()
    worker = null
    workerSource = null
    frameInFlight = false
    clearOverlay()
    delegate.value = null
    errorMessage.value = null
  }

  function fail(message: string): void {
    stop()
    state.value = 'unavailable'
    errorMessage.value = message
  }

  function armWatchdog(activeGeneration: number, delay: number, message: string): void {
    clearWatchdog()
    watchdog = setTimeout(() => {
      if (activeGeneration === generation) fail(message)
    }, delay)
  }

  function scheduleCapture(activeGeneration: number, delay = frameIntervalMs): void {
    if (
      activeGeneration !== generation ||
      !worker ||
      frameTimer !== undefined ||
      state.value !== 'ready' ||
      document.hidden
    ) {
      return
    }
    frameTimer = setTimeout(() => {
      frameTimer = undefined
      void captureFrame(activeGeneration)
    }, delay)
  }

  async function captureFrame(activeGeneration: number): Promise<void> {
    const source = workerSource
    const activeWorker = worker
    if (
      activeGeneration !== generation ||
      !activeWorker ||
      frameInFlight ||
      document.hidden ||
      !source ||
      source !== image.value ||
      !enabled.value
    ) {
      return
    }

    const frame = getSourceFrame(source)
    if (!frame.ready || frame.width < 1 || frame.height < 1) {
      clearOverlay()
      scheduleCapture(activeGeneration)
      return
    }

    frameInFlight = true
    frameStartedAt = performance.now()
    armWatchdog(
      activeGeneration,
      FRAME_TIMEOUT_MS,
      'Mesh wajah berhenti merespons. Video kamera tetap berjalan.',
    )
    let bitmap: ImageBitmap | undefined
    try {
      const meshSize = getFaceMeshInputSize(frame.width, frame.height)
      bitmap =
        meshSize.width === frame.width && meshSize.height === frame.height
          ? await createImageBitmap(source)
          : await createImageBitmap(source, {
              resizeWidth: meshSize.width,
              resizeHeight: meshSize.height,
              resizeQuality: 'low',
            })
      if (
        activeGeneration !== generation ||
        activeWorker !== worker ||
        source !== image.value ||
        !enabled.value ||
        document.hidden
      ) {
        return
      }
      activeWorker.postMessage({ type: 'frame', bitmap, timestamp: frameStartedAt }, [bitmap])
      bitmap = undefined // Ownership transferred to the worker.
    } catch {
      if (activeGeneration === generation) {
        fail('Browser tidak dapat membaca stream untuk mesh wajah.')
      }
    } finally {
      bitmap?.close()
    }
  }

  function startForSource(source: LandmarkSource | null, active: boolean, preferCpu = false): void {
    if (worker && workerSource === source && active && !document.hidden) return
    stop()
    if (!source || !active || document.hidden) {
      state.value = 'idle'
      return
    }

    if (typeof Worker === 'undefined' || typeof createImageBitmap === 'undefined') {
      fail('Browser ini belum mendukung pemroses mesh wajah.')
      return
    }

    state.value = 'loading'
    const activeGeneration = generation
    try {
      const activeWorker = new Worker(
        new URL('../workers/faceLandmarker.worker.ts', import.meta.url),
        { type: 'module', name: 'presensi-face-mesh' },
      )
      worker = activeWorker
      workerSource = source
      activeWorker.addEventListener('message', (event: MessageEvent<WorkerResponse>) => {
        if (
          activeGeneration !== generation ||
          activeWorker !== worker ||
          source !== image.value ||
          !enabled.value ||
          document.hidden
        ) {
          return
        }
        const message = event.data
        if (message.type === 'ready') {
          if (state.value !== 'loading') return
          clearWatchdog()
          state.value = 'ready'
          delegate.value = message.delegate
          scheduleCapture(activeGeneration)
        } else if (message.type === 'result') {
          if (state.value !== 'ready' || !frameInFlight) return
          clearWatchdog()
          frameInFlight = false
          faces.value = message.faces
          frameSize.value = { width: message.width, height: message.height }
          const now = performance.now()
          resultTimes.push(now)
          resultTimes = resultTimes.filter((time) => now - time <= 2000)
          const windowMs = now - (resultTimes[0] ?? now)
          fps.value = windowMs > 0 ? Math.round(((resultTimes.length - 1) * 1000) / windowMs) : null
          scheduleCapture(activeGeneration, Math.max(0, frameIntervalMs - (now - frameStartedAt)))
        } else {
          fail(message.message)
        }
      })
      const onWorkerError = () => {
        if (activeGeneration !== generation) return
        fail('Pemroses mesh wajah tidak dapat dijalankan pada browser ini.')
      }
      activeWorker.addEventListener('error', onWorkerError)
      activeWorker.addEventListener('messageerror', onWorkerError)
      armWatchdog(
        activeGeneration,
        INITIALIZE_TIMEOUT_MS,
        'Memuat mesh wajah terlalu lama. Video kamera tetap berjalan.',
      )
      // Fetch the asset URL modules only when an active source opts into mesh.
      void Promise.all([
        import('@mediapipe/tasks-vision/vision_wasm_module_internal.js?url'),
        import('@mediapipe/tasks-vision/vision_wasm_module_internal.wasm?url'),
      ])
        .then(([loader, binary]) => {
          if (
            activeGeneration !== generation ||
            activeWorker !== worker ||
            source !== image.value ||
            !enabled.value ||
            document.hidden
          ) {
            return
          }
          activeWorker.postMessage({
            type: 'initialize',
            modelUrl: new URL('/models/face_landmarker.task', window.location.origin).href,
            wasmLoaderPath: loader.default,
            wasmBinaryPath: binary.default,
            preferCpu,
          })
        })
        .catch(onWorkerError)
    } catch {
      fail('Pemroses mesh wajah tidak dapat dijalankan pada browser ini.')
    }
  }

  function onVisibilityChange(): void {
    startForSource(image.value, enabled.value)
  }

  watch(
    () => [image.value, enabled.value] as const,
    ([source, active]) => startForSource(source, active),
    { flush: 'post' },
  )
  onMounted(() => {
    document.addEventListener('visibilitychange', onVisibilityChange)
    startForSource(image.value, enabled.value)
  })

  onBeforeUnmount(() => {
    document.removeEventListener('visibilitychange', onVisibilityChange)
    stop()
  })

  function retry(): void {
    if (state.value === 'unavailable') startForSource(image.value, enabled.value, true)
  }

  return { faces, state, fps, frameSize, delegate, errorMessage, retry }
}
