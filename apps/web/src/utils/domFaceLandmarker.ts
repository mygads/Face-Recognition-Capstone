import { FaceLandmarker, FilesetResolver } from '@mediapipe/tasks-vision'
import { toFaceOverlayFaces } from './faceLandmarks'
import { getFaceMeshInputSize } from './faceMeshPerformance'
import type { LandmarkSource } from '../composables/useFaceLandmarks'

// WebKit has had incompatible worker WebGL/OffscreenCanvas implementations.
// Use an explicit DOM canvas and CPU on Apple mobile devices and Safari.
// All pixels remain in the browser; this is never the attendance decision.
export async function createDomFaceLandmarker(signal: AbortSignal) {
  // The DOM runtime loads a classic script; the worker's ES module loader
  // uses import.meta and cannot be loaded as a classic script.
  const [loader, binary] = await Promise.all([
    import('@mediapipe/tasks-vision/vision_wasm_internal.js?url'),
    import('@mediapipe/tasks-vision/vision_wasm_internal.wasm?url'),
  ])
  signal.throwIfAborted()
  const response = await fetch(new URL('/models/face_landmarker.task', location.origin), {
    cache: 'force-cache',
    signal,
  })
  if (!response.ok) throw new Error('Local face model unavailable')
  const modelAssetBuffer = new Uint8Array(await response.arrayBuffer())
  signal.throwIfAborted()
  const files = await FilesetResolver.forVisionTasks('', false)
  signal.throwIfAborted()
  const glCanvas = document.createElement('canvas')
  const input = document.createElement('canvas')
  const context = input.getContext('2d')
  if (!context) throw new Error('Camera frame canvas unavailable')
  const landmarker = await FaceLandmarker.createFromOptions(
    { ...files, wasmLoaderPath: loader.default, wasmBinaryPath: binary.default },
    {
      canvas: glCanvas,
      baseOptions: { modelAssetBuffer, delegate: 'CPU' },
      runningMode: 'VIDEO',
      numFaces: 2,
      minFaceDetectionConfidence: 0.5,
      minFacePresenceConfidence: 0.5,
      minTrackingConfidence: 0.5,
      outputFaceBlendshapes: false,
      outputFacialTransformationMatrixes: false,
    },
  )
  let closed = false
  let lastTimestamp = 0
  function close() {
    if (closed) return
    closed = true
    try {
      landmarker.close()
    } finally {
      input.width = input.height = 0
      glCanvas.width = glCanvas.height = 0
    }
  }
  if (signal.aborted) {
    close()
    signal.throwIfAborted()
  }
  return {
    detect(
      source: LandmarkSource | HTMLCanvasElement,
      width: number,
      height: number,
      timestamp: number,
    ) {
      if (closed) throw new Error('Landmark session closed')
      const size = getFaceMeshInputSize(width, height, 320, 76_800)
      if (input.width !== size.width || input.height !== size.height) {
        input.width = size.width
        input.height = size.height
      }
      context.drawImage(source, 0, 0, size.width, size.height)
      lastTimestamp = Math.max(timestamp, lastTimestamp + 1)
      const result = landmarker.detectForVideo(input, lastTimestamp)
      return { faces: toFaceOverlayFaces(result.faceLandmarks), ...size }
    },
    close,
  }
}

export type DomFaceLandmarker = Awaited<ReturnType<typeof createDomFaceLandmarker>>
