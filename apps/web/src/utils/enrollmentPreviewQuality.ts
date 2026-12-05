/**
 * Local, advisory guidance only. The server validates the original captures
 * with the configured YuNet detector and quality policy. No images retained.
 */
export type PreviewBox = { x: number; y: number; width: number; height: number }
export type PreviewMetrics = { brightness: number; sharpness: number }
export type PreviewSample = { box: PreviewBox; at: number }
export type PreviewCheck = { label: string; tone: 'ready' | 'adjust' | 'pending' }

export function measurePreviewPixels(
  rgba: Uint8ClampedArray,
  width: number,
  height: number,
): PreviewMetrics | null {
  if (width < 3 || height < 3 || rgba.length !== width * height * 4) return null
  const gray = new Float32Array(width * height)
  let total = 0
  for (let i = 0; i < gray.length; i++) {
    const p = i * 4
    gray[i] = 0.299 * rgba[p] + 0.587 * rgba[p + 1] + 0.114 * rgba[p + 2]
    total += gray[i]
  }
  let sum = 0
  let squares = 0
  const count = (width - 2) * (height - 2)
  for (let y = 1; y < height - 1; y++) {
    for (let x = 1; x < width - 1; x++) {
      const i = y * width + x
      const lap = gray[i - 1] + gray[i + 1] + gray[i - width] + gray[i + width] - 4 * gray[i]
      sum += lap
      squares += lap * lap
    }
  }
  return {
    brightness: total / gray.length,
    sharpness: Math.max(0, squares / count - (sum / count) ** 2),
  }
}

export function sampleFacePixels(video: HTMLVideoElement, box: PreviewBox): PreviewMetrics | null {
  // Sample only the visible face region, not the full scene. Bound the
  // amount of work and discard the temporary canvas immediately.
  const width = video.videoWidth
  const height = video.videoHeight
  const x = Math.max(0, Math.floor(box.x * width))
  const y = Math.max(0, Math.floor(box.y * height))
  const w = Math.min(width - x, Math.ceil(box.width * width))
  const h = Math.min(height - y, Math.ceil(box.height * height))
  if (w < 3 || h < 3) return null
  try {
    const scale = Math.min(1, 256 / Math.max(w, h))
    const canvas = document.createElement('canvas')
    canvas.width = Math.max(3, Math.round(w * scale))
    canvas.height = Math.max(3, Math.round(h * scale))
    const context = canvas.getContext('2d', { willReadFrequently: true })
    if (!context) return null
    context.drawImage(video, x, y, w, h, 0, 0, canvas.width, canvas.height)
    return measurePreviewPixels(
      context.getImageData(0, 0, canvas.width, canvas.height).data,
      canvas.width,
      canvas.height,
    )
  } catch {
    return null
  }
}

export function previewChecks(
  box: PreviewBox,
  width: number,
  height: number,
  metrics: PreviewMetrics | null,
  previous: PreviewSample | null,
  now: number,
): PreviewCheck[] {
  const small = Math.min(box.width * width, box.height * height) < 80
  const clipped =
    box.x < 0.025 || box.y < 0.025 || box.x + box.width > 0.975 || box.y + box.height > 0.975
  const centered =
    Math.abs(box.x + box.width / 2 - 0.5) <= 0.23 && Math.abs(box.y + box.height / 2 - 0.5) <= 0.23
  const position: PreviewCheck = small
    ? { label: 'Dekatkan wajah ke kamera', tone: 'adjust' }
    : clipped || !centered
      ? { label: 'Posisikan seluruh wajah di tengah', tone: 'adjust' }
      : { label: 'Posisi wajah baik', tone: 'ready' }
  const lighting: PreviewCheck = !metrics
    ? { label: 'Cahaya belum dapat diperiksa', tone: 'pending' }
    : metrics.brightness < 35
      ? { label: 'Terlalu gelap — tambah cahaya dari depan', tone: 'adjust' }
      : metrics.brightness > 225
        ? { label: 'Terlalu terang — kurangi cahaya langsung', tone: 'adjust' }
        : { label: 'Cahaya terlihat cukup', tone: 'ready' }
  const focus: PreviewCheck = !metrics
    ? { label: 'Fokus belum dapat diperiksa', tone: 'pending' }
    : metrics.sharpness < 35
      ? { label: 'Gambar tampak buram — tahan posisi dan periksa fokus', tone: 'adjust' }
      : { label: 'Gambar terlihat cukup tajam', tone: 'ready' }
  const comparable = previous && now - previous.at > 0 && now - previous.at <= 1800
  const moving =
    comparable &&
    Math.max(
      Math.abs(box.x + box.width / 2 - previous.box.x - previous.box.width / 2),
      Math.abs(box.y + box.height / 2 - previous.box.y - previous.box.height / 2),
      Math.abs(box.width - previous.box.width),
      Math.abs(box.height - previous.box.height),
    ) > 0.045
  const stability: PreviewCheck = !comparable
    ? { label: 'Tahan posisi sebentar', tone: 'pending' }
    : moving
      ? { label: 'Wajah bergerak — diam sejenak saat foto diambil', tone: 'adjust' }
      : { label: 'Posisi terlihat stabil', tone: 'ready' }
  return [position, lighting, focus, stability]
}
