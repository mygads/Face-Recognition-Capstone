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

export async function captureFrameBurst(
  video: HTMLVideoElement,
  count: number,
  signal: AbortSignal,
  eligible: () => boolean = () => true,
  onFrame?: (completed: number, total: number) => void,
): Promise<ArrayBuffer> {
  if (count < 3 || count > 5) throw new Error('Konfigurasi frame tidak valid.')
  const canvas = document.createElement('canvas')
  const context = canvas.getContext('2d', { alpha: false })
  if (!context) throw new Error('Browser tidak mendukung capture gambar.')
  const frames: ArrayBuffer[] = []
  let previous = -1
  try {
    for (let index = 0; index < count; index++) {
      if (index) await delay(140, signal)
      ensureCaptureEligible(signal, eligible)
      previous = await waitForFreshFrame(video, previous, signal)
      ensureCaptureEligible(signal, eligible)
      const scale = Math.min(1, 960 / Math.max(video.videoWidth, video.videoHeight))
      const width = Math.max(1, Math.round(video.videoWidth * scale))
      const height = Math.max(1, Math.round(video.videoHeight * scale))
      if (canvas.width !== width) canvas.width = width
      if (canvas.height !== height) canvas.height = height
      context.drawImage(video, 0, 0, canvas.width, canvas.height)
      const blob = await new Promise<Blob | null>((resolve) =>
        canvas.toBlob(resolve, 'image/jpeg', 0.8),
      )
      signal.throwIfAborted()
      if (!blob || blob.size > MAX_JPEG_BYTES)
        throw new Error('Ukuran gambar kamera terlalu besar.')
      frames.push(await blob.arrayBuffer())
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
