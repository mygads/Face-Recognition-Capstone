import { onBeforeUnmount, onMounted, ref, shallowRef, watch, type Ref } from 'vue'
import type { OverlayFace } from '../components/FaceOverlay.vue'
import type { DomFaceLandmarker } from '../utils/domFaceLandmarker'
import { FACE_MESH_TARGET_FPS, getFaceMeshInputSize } from '../utils/faceMeshPerformance'

// Diagnostic UI only. A stalled browser worker must not retain old annotations.
const INITIALIZE_TIMEOUT_MS = 30_000
const FRAME_TIMEOUT_MS = 2_000
const FRAME_INTERVAL_MS = 1000 / FACE_MESH_TARGET_FPS
const DOM_FRAME_INTERVAL_MS = 250

export function preferDomFaceMesh(
  userAgent: string,
  platform: string,
  touchPoints: number,
): boolean {
  const appleMobile =
    /iPhone|iPad|iPod/i.test(userAgent) || (/Mac/i.test(platform) && touchPoints > 1)
  const safari =
    /AppleWebKit/i.test(userAgent) &&
    /Safari/i.test(userAgent) &&
    !/Chrome|Chromium|Edg|OPR|Android/i.test(userAgent)
  return appleMobile || safari
}

// Fetch only static resources while the operator selects a lab. Camera access
// and inference still start only in the mounted capture component.
export async function warmWebCameraAssets() {
  if (
    document.hidden ||
    (navigator as Navigator & { connection?: { saveData?: boolean } }).connection?.saveData
  )
    return
  const dom = preferDomFaceMesh(navigator.userAgent, navigator.platform, navigator.maxTouchPoints)
  const warm = async (url: string) => {
    const response = await fetch(url, { cache: 'force-cache' })
    if (response.ok) await response.arrayBuffer()
  }
  const binary = dom
    ? import('@mediapipe/tasks-vision/vision_wasm_internal.wasm?url')
    : import('@mediapipe/tasks-vision/vision_wasm_module_internal.wasm?url')
  await Promise.allSettled([
    warm('/models/face_landmarker.task'),
    binary.then((asset) => warm(asset.default)),
  ])
}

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
  options: { frameIntervalMs?: number; snapshot?: () => HTMLCanvasElement | undefined } = {},
) {
  const frameIntervalMs = Math.max(FRAME_INTERVAL_MS, options.frameIntervalMs ?? 0)
  const faces = shallowRef<OverlayFace[]>([])
  const state = ref<'idle' | 'loading' | 'ready' | 'unavailable'>('idle')
  const fps = ref<number | null>(null)
  const frameSize = ref({ width: 0, height: 0 })
  const delegate = ref<'GPU' | 'CPU' | null>(null)
  const errorMessage = ref<string | null>(null)
  let worker: Worker | null = null
  let domMesh: DomFaceLandmarker | null = null
  let domController: AbortController | null = null
  const useDomMesh = preferDomFaceMesh(
    navigator.userAgent,
    navigator.platform,
    navigator.maxTouchPoints,
  )
  const captureInterval = useDomMesh
    ? Math.max(DOM_FRAME_INTERVAL_MS, frameIntervalMs)
    : frameIntervalMs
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
    domController?.abort()
    domController = null
    try {
      domMesh?.close()
    } catch {
      // A lost WebGL context must not prevent camera cleanup.
    }
    domMesh = null
    workerSource = null
    frameInFlight = false
    clearOverlay()
    delegate.value = null
    errorMessage.value = null
  }

  function fail(message: string): void {
    // A GPU can initialize successfully then fail on its first real frame.
    const recover =
      worker &&
      delegate.value === 'GPU' &&
      !document.hidden &&
      enabled.value &&
      workerSource === image.value
    stop()
    if (recover) {
      startForSource(image.value, true, true)
      return
    }
    state.value = 'unavailable'
    errorMessage.value = message
  }

  function armWatchdog(activeGeneration: number, delay: number, message: string): void {
    clearWatchdog()
    watchdog = setTimeout(() => {
      if (activeGeneration === generation) fail(message)
    }, delay)
  }

  function scheduleCapture(activeGeneration: number, delay = captureInterval): void {
    if (
      activeGeneration !== generation ||
      (!worker && !domMesh) ||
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
    const activeDomMesh = domMesh
    if (
      activeGeneration !== generation ||
      (!activeWorker && !activeDomMesh) ||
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

    // Freeze the exact video sample used for this mesh until the result arrives.
    // Only opted-in web capture uses this single reusable canvas.
    const snapshot = options.snapshot?.()
    if (snapshot && 'videoWidth' in source) {
      const scale = Math.min(1, 960 / Math.max(frame.width, frame.height))
      try {
        const w = Math.round(frame.width * scale)
        const h = Math.round(frame.height * scale)
        if (snapshot.width !== w) snapshot.width = w
        if (snapshot.height !== h) snapshot.height = h
        const context = snapshot.getContext('2d')
        if (!context) throw new Error()
        context.drawImage(source, 0, 0, w, h)
      } catch {
        snapshot.width = 0
        fail('Gambar kamera tidak tersedia. Muat ulang panduan wajah.')
        return
      }
    }
    const input = snapshot ?? source
    frameInFlight = true
    frameStartedAt = performance.now()
    if (activeDomMesh) {
      // Synchronous MediaPipe inference on the DOM thread. Use small frames,
      // one inference at a time, and at least as much rest as work.
      try {
        const result = activeDomMesh.detect(
          input,
          snapshot?.width ?? frame.width,
          snapshot?.height ?? frame.height,
          frameStartedAt,
        )
        if (activeGeneration !== generation || activeDomMesh !== domMesh) return
        publishResult(result.faces, result.width, result.height)
        const elapsed = performance.now() - frameStartedAt
        frameInFlight = false
        scheduleCapture(activeGeneration, Math.max(captureInterval - elapsed, elapsed, 50))
      } catch {
        if (activeGeneration === generation)
          fail('Panduan wajah tidak dapat diproses di browser ini. Kamera tetap berjalan.')
      }
      return
    }
    if (!activeWorker) return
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
          ? await createImageBitmap(input)
          : await createImageBitmap(input, {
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

  function publishResult(nextFaces: OverlayFace[], width: number, height: number): void {
    faces.value = nextFaces
    frameSize.value = { width, height }
    const now = performance.now()
    resultTimes.push(now)
    resultTimes = resultTimes.filter((time) => now - time <= 2000)
    const windowMs = now - (resultTimes[0] ?? now)
    fps.value = windowMs > 0 ? Math.round(((resultTimes.length - 1) * 1000) / windowMs) : null
  }

  async function startDomMesh(source: LandmarkSource, activeGeneration: number): Promise<void> {
    workerSource = source
    const controller = new AbortController()
    domController = controller
    armWatchdog(
      activeGeneration,
      45_000,
      'Memuat panduan wajah terlalu lama. Video kamera tetap berjalan.',
    )
    try {
      const { createDomFaceLandmarker } = await import('../utils/domFaceLandmarker')
      if (activeGeneration !== generation || controller.signal.aborted) return
      const mesh = await createDomFaceLandmarker(controller.signal)
      if (
        activeGeneration !== generation ||
        controller.signal.aborted ||
        source !== image.value ||
        !enabled.value ||
        document.hidden
      ) {
        mesh.close()
        return
      }
      domMesh = mesh
      clearWatchdog()
      delegate.value = 'CPU'
      state.value = 'ready'
      scheduleCapture(activeGeneration)
    } catch {
      if (activeGeneration === generation && !controller.signal.aborted)
        fail('Panduan wajah tidak dapat dimuat di browser ini. Kamera tetap berjalan.')
    }
  }

  function startForSource(source: LandmarkSource | null, active: boolean, preferCpu = false): void {
    if (
      (worker || domMesh || domController) &&
      workerSource === source &&
      active &&
      !document.hidden
    )
      return
    stop()
    if (!source || !active || document.hidden) {
      state.value = 'idle'
      return
    }

    if (useDomMesh) {
      state.value = 'loading'
      void startDomMesh(source, generation)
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
          publishResult(message.faces, message.width, message.height)
          scheduleCapture(
            activeGeneration,
            Math.max(0, frameIntervalMs - (performance.now() - frameStartedAt)),
          )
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
