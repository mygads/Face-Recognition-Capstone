import type { NormalizedBox } from './faceBoxFit'

export function measureDetail(pixels: Uint8ClampedArray, width: number) {
  const gray = new Float32Array(pixels.length / 4)
  let sum = 0,
    detail = 0
  for (let i = 0; i < gray.length; i++) {
    const value = pixels[i * 4] * 0.299 + pixels[i * 4 + 1] * 0.587 + pixels[i * 4 + 2] * 0.114
    gray[i] = value
    sum += value
  }
  for (let i = width + 1; i < gray.length - width - 1; i++) {
    if (i % width === 0 || i % width === width - 1) continue
    const lap = 4 * gray[i] - gray[i - 1] - gray[i + 1] - gray[i - width] - gray[i + width]
    detail += lap * lap
  }
  return { brightness: sum / gray.length, detail: detail / gray.length }
}

export function cameraMeter() {
  const canvas = document.createElement('canvas')
  canvas.width = canvas.height = 96
  const ctx = canvas.getContext('2d', { willReadFrequently: true })
  return (video: HTMLVideoElement, face: NormalizedBox) => {
    if (!ctx || video.readyState < 2 || !video.videoWidth || !video.videoHeight) return
    const { x, y, width, height } = face
    try {
      ctx.drawImage(
        video,
        x * video.videoWidth,
        y * video.videoHeight,
        width * video.videoWidth,
        height * video.videoHeight,
        0,
        0,
        96,
        96,
      )
      return measureDetail(ctx.getImageData(0, 0, 96, 96).data, 96)
    } catch {
      return
    } finally {
      ctx.clearRect(0, 0, 96, 96)
    }
  }
}

export function frameHint(sample?: ReturnType<typeof measureDetail>) {
  if (!sample) return ''
  if (sample.brightness < 55) return 'Wajah redup. Hadap ke arah cahaya.'
  if (sample.brightness > 215) return 'Wajah terlalu terang. Hindari sorotan langsung.'
  if (sample.detail < 20) return 'Tahan posisi agar kamera fokus.'
  return ''
}

const MAX_JPEG_BYTES = 512 * 1024

export function packCaptureFrames(frames: ArrayBuffer[]): ArrayBuffer {
  if (frames.length < 3 || frames.length > 5) throw new Error('Jumlah frame tidak valid.')
  let size = 4
  for (const frame of frames) {
    const bytes = new Uint8Array(frame)
    if (
      bytes.length < 4 ||
      bytes.length > MAX_JPEG_BYTES ||
      bytes[0] !== 255 ||
      bytes[1] !== 216 ||
      bytes[bytes.length - 2] !== 255 ||
      bytes[bytes.length - 1] !== 217
    ) {
      throw new Error('Frame JPEG tidak valid.')
    }
    size += 4 + bytes.length
  }
  const result = new ArrayBuffer(size)
  const view = new DataView(result)
  const bytes = new Uint8Array(result)
  view.setUint32(0, frames.length)
  let offset = 4
  for (const frame of frames) {
    view.setUint32(offset, frame.byteLength)
    offset += 4
    bytes.set(new Uint8Array(frame), offset)
    offset += frame.byteLength
  }
  return result
}

export async function delay(ms: number, signal: AbortSignal): Promise<void> {
  signal.throwIfAborted()
  await new Promise<void>((resolve, reject) => {
    const abort = () => {
      clearTimeout(timer)
      reject(signal.reason)
    }
    const timer = setTimeout(() => {
      signal.removeEventListener('abort', abort)
      resolve()
    }, ms)
    signal.addEventListener('abort', abort, { once: true })
  })
}

export class StalledCameraError extends Error {
  constructor() {
    super('Gambar kamera tidak berubah. Periksa kamera lalu coba lagi.')
  }
}

async function waitForFreshFrame(video: HTMLVideoElement, previous: number, signal: AbortSignal) {
  const deadline = performance.now() + 2500
  while (performance.now() < deadline) {
    signal.throwIfAborted()
    if (
      video.readyState >= 2 &&
      video.videoWidth > 0 &&
      video.videoHeight > 0 &&
      video.currentTime > previous
    )
      return video.currentTime
    await delay(35, signal)
  }
  throw new StalledCameraError()
}

export function ensureCaptureEligible(signal: AbortSignal, eligible: () => boolean): void {
  signal.throwIfAborted()
  if (!eligible()) throw new Error('Posisi wajah berubah. Pemindaian dibatalkan.')
}

// Scale the whole image once per attempt. Keep bystanders visible to the server.
export function captureScale(
  width: number,
  height: number,
  targetFace?: { width: number; height: number },
  retryBlur = false,
  webcamProfile = false,
) {
  const normal = Math.min(1, 960 / Math.max(width, height))
  // The tested desktop profile loses face detail if resampled to VGA.
  if (webcamProfile && width === 800 && height === 600) return 1
  // A VGA retry should never throw away detail from the source webcam.
  if (Math.max(width, height) <= 640) return 1
  if (!targetFace) return normal
  const facePixels = Math.min(width * targetFace.width, height * targetFace.height)
  if (!Number.isFinite(facePixels) || facePixels <= 0) return normal
  // Approximate the face size of the pilot enrollment images, preserving detail
  // on small faces. This is a resize target, never an acceptance criterion.
  return Math.min(
    normal,
    Math.max(
      (retryBlur ? 512 : 640) / Math.max(width, height),
      (retryBlur ? 120 : 160) / facePixels,
    ),
  )
}

export async function captureFrameBurst(
  video: HTMLVideoElement,
  count: number,
  signal: AbortSignal,
  eligible: () => boolean = () => true,
  onFrame?: (completed: number, total: number) => void,
  targetFace?: { width: number; height: number },
  retryBlur = false,
  onChunk?: (frame: ArrayBuffer) => void,
  initial: HTMLCanvasElement[] = [],
  webcamProfile = false,
): Promise<ArrayBuffer> {
  if (count < 3 || count > 5) throw new Error('Konfigurasi frame tidak valid.')
  const canvas = document.createElement('canvas')
  const context = canvas.getContext('2d', { alpha: false })
  if (!context) throw new Error('Browser tidak mendukung capture gambar.')
  const frames: ArrayBuffer[] = []
  const meter = targetFace && 'x' in targetFace && 'y' in targetFace ? cameraMeter() : undefined
  const scale = captureScale(
    video.videoWidth,
    video.videoHeight,
    targetFace,
    retryBlur,
    webcamProfile,
  )
  let repeats = 0
  let previous = -1
  let nextCaptureAt = 0
  try {
    while (frames.length < count) {
      // JPEG encoding already consumes part of the interval between samples.
      const remaining = nextCaptureAt - performance.now()
      if (remaining > 0) await delay(Math.ceil(remaining), signal)
      ensureCaptureEligible(signal, eligible)
      const seed = initial[frames.length]
      if (!seed) previous = await waitForFreshFrame(video, previous, signal)
      ensureCaptureEligible(signal, eligible)

      const width = Math.max(1, Math.round(video.videoWidth * scale))
      const height = Math.max(1, Math.round(video.videoHeight * scale))
      if (canvas.width !== width) canvas.width = width
      if (canvas.height !== height) canvas.height = height
      // Match the 100 ms observation interval used by browser inference.
      nextCaptureAt = seed ? 0 : performance.now() + 100
      context.drawImage(seed ?? video, 0, 0, canvas.width, canvas.height)
      // Keep one full frame per window. Compare only local face detail, never identity.
      // The last frame also contributes to the server's final decision.
      if (!seed && meter && targetFace) {
        let best = meter(video, targetFace as NormalizedBox)
        if (best) {
          // Sample within the existing 100ms slot. A brief autofocus
          // adjustment should not force us to send the softest frame.
          const baseline = best.brightness
          for (const offset of [34, 68]) {
            const remaining = nextCaptureAt - 100 + offset - performance.now()
            if (remaining > 0) await delay(Math.ceil(remaining), signal)
            ensureCaptureEligible(signal, eligible)
            if (video.currentTime > previous) {
              const next = meter(video, targetFace as NormalizedBox)
              if (
                next &&
                next.detail > best.detail &&
                Math.abs(next.brightness - 128) <= Math.abs(baseline - 128) + 12
              ) {
                best = next
                previous = video.currentTime
                context.drawImage(video, 0, 0, canvas.width, canvas.height)
              }
            }
          }
        }
      }
      const encode = (quality: number) =>
        new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, 'image/jpeg', quality))
      // Preserve the native samples on low-resolution retries, while keeping
      // the same byte limit and the normal bandwidth on the first attempt.
      const preserveDetail =
        targetFace &&
        ((retryBlur && Math.max(width, height) <= 640) ||
          (webcamProfile && width === 800 && height === 600))
      let blob = await encode(preserveDetail ? 1 : targetFace ? 0.9 : 0.8)
      if (preserveDetail && blob && blob.size > MAX_JPEG_BYTES) blob = await encode(0.9)
      signal.throwIfAborted()
      if (!blob || blob.size > MAX_JPEG_BYTES)
        throw new Error('Ukuran gambar kamera terlalu besar.')
      const encoded = await blob.arrayBuffer()
      const bytes = new Uint8Array(encoded)
      if (
        frames.some((f) => {
          if (f.byteLength !== encoded.byteLength) return false
          const existing = new Uint8Array(f)
          return bytes.every((value, i) => existing[i] === value)
        })
      ) {
        if (seed || ++repeats > count) throw new StalledCameraError()
        continue
      }
      frames.push(encoded)
      signal.throwIfAborted()
      if (frames.length < count) onChunk?.(encoded)
      onFrame?.(frames.length, count)
    }
    ensureCaptureEligible(signal, eligible)
    return packCaptureFrames(frames)
  } finally {
    canvas.width = 0
    canvas.height = 0
    frames.length = 0
  }
}

// HTTP/1 and browsers that serialize streams as text keep the ordinary binary POST.
export function canStreamCapture() {
  if (typeof ReadableStream === 'undefined' || typeof Request === 'undefined') return false
  const connection = performance.getEntriesByType('navigation')[0] as
    PerformanceNavigationTiming | undefined
  if (!['h2', 'h3'].includes(connection?.nextHopProtocol ?? '')) return false
  try {
    let read = false
    const init = {
      method: 'POST',
      body: new ReadableStream({
        start(c) {
          c.close()
        },
      }),
      get duplex() {
        read = true
        return 'half'
      },
    }
    const req = new Request(location.href, init)
    return read && !req.headers.has('Content-Type')
  } catch {
    return false
  }
}

export function burstStream(count: number) {
  let controller!: ReadableStreamDefaultController<Uint8Array>
  let offset = 4
  let cancelled = false
  const body = new ReadableStream<Uint8Array>({
    start(c) {
      controller = c
      const header = new Uint8Array(4)
      new DataView(header.buffer).setUint32(0, count)
      c.enqueue(header)
    },
    cancel() {
      cancelled = true
    },
  })
  return {
    body,
    push(frame: ArrayBuffer) {
      if (cancelled) return
      const chunk = new Uint8Array(frame.byteLength + 4)
      new DataView(chunk.buffer).setUint32(0, frame.byteLength)
      chunk.set(new Uint8Array(frame), 4)
      offset += chunk.length
      controller.enqueue(chunk)
    },
    finish(bytes: ArrayBuffer) {
      if (cancelled) return
      controller.enqueue(new Uint8Array(bytes, offset))
      controller.close()
    },
    abort() {
      if (!cancelled) controller.error(new Error('Capture cancelled'))
    },
  }
}
