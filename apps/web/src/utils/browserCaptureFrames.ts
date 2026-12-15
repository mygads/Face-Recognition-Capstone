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
  throw new Error('Kamera tidak mengirim frame baru.')
}

export function ensureCaptureEligible(signal: AbortSignal, eligible: () => boolean): void {
  signal.throwIfAborted()
  if (!eligible()) throw new Error('Posisi wajah berubah. Ulangi pemindaian tanpa mengirim gambar.')
}

// Scale the whole image once per attempt. Keep bystanders visible to the server.
export function captureScale(
  width: number,
  height: number,
  targetFace?: { width: number; height: number },
  retryBlur = false,
) {
  const normal = Math.min(1, 960 / Math.max(width, height))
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
): Promise<ArrayBuffer> {
  if (count < 3 || count > 5) throw new Error('Konfigurasi frame tidak valid.')
  const canvas = document.createElement('canvas')
  const context = canvas.getContext('2d', { alpha: false })
  if (!context) throw new Error('Browser tidak mendukung capture gambar.')
  const frames: ArrayBuffer[] = []
  const scale = captureScale(video.videoWidth, video.videoHeight, targetFace, retryBlur)
  let repeats = 0
  let previous = -1
  let nextCaptureAt = 0
  try {
    while (frames.length < count) {
      // JPEG encoding already consumes part of the interval between samples.
      const remaining = nextCaptureAt - performance.now()
      if (remaining > 0) await delay(Math.ceil(remaining), signal)
      ensureCaptureEligible(signal, eligible)
      previous = await waitForFreshFrame(video, previous, signal)
      ensureCaptureEligible(signal, eligible)

      const width = Math.max(1, Math.round(video.videoWidth * scale))
      const height = Math.max(1, Math.round(video.videoHeight * scale))
      if (canvas.width !== width) canvas.width = width
      if (canvas.height !== height) canvas.height = height
      // Match the 100 ms observation interval used by browser inference.
      nextCaptureAt = performance.now() + 100
      context.drawImage(video, 0, 0, canvas.width, canvas.height)
      const blob = await new Promise<Blob | null>((resolve) =>
        canvas.toBlob(resolve, 'image/jpeg', targetFace ? 0.9 : 0.8),
      )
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
        if (++repeats > count)
          throw new Error('Gambar kamera tidak berubah. Periksa kamera lalu coba lagi.')
        continue
      }
      frames.push(encoded)
      signal.throwIfAborted()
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
