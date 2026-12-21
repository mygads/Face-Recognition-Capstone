import { describe, expect, it, vi } from 'vitest'
import {
  burstStream,
  StalledCameraError,
  frameHint,
  measureDetail,
  captureFrameBurst,
  captureScale,
  delay,
  ensureCaptureEligible,
  packCaptureFrames,
} from './browserCaptureFrames'

function jpeg(value: number): ArrayBuffer {
  return new Uint8Array([255, 216, value, 255, 217]).buffer
}

describe('browser capture binary framing', () => {
  it('keeps detail on profiled cameras and recompresses oversized frames before sending', async () => {
    const encodings: number[] = []
    const canvas = {
      getContext: () => ({ drawImage: vi.fn() }),
      toBlob: (done: (b: unknown) => void, _: string, quality: number) => {
        encodings.push(quality)
        done({ size: quality === 1 ? 600000 : 5, arrayBuffer: () => jpeg(encodings.length) })
      },
    }
    vi.stubGlobal('document', { createElement: () => canvas })
    try {
      const seed = canvas as unknown as HTMLCanvasElement
      const result = await captureFrameBurst(
        { videoWidth: 800, videoHeight: 600 } as HTMLVideoElement,
        3,
        new AbortController().signal,
        undefined,
        undefined,
        { width: 0.4, height: 0.5 },
        false,
        undefined,
        [seed, seed, seed],
        true,
      )
      expect(encodings).toEqual([1, 0.9, 1, 0.9, 1, 0.9])
      expect(result).toEqual(packCaptureFrames([jpeg(2), jpeg(4), jpeg(6)]))
    } finally {
      vi.unstubAllGlobals()
    }
  })
  it('discards a duplicate blink sample before the final upload', async () => {
    const canvas = {
      getContext: () => ({ drawImage: vi.fn() }),
      toBlob: (resolve: (blob: unknown) => void) =>
        resolve({ size: 5, arrayBuffer: () => jpeg(1) }),
    }
    vi.stubGlobal('document', { createElement: () => canvas })
    try {
      const chunk = vi.fn()
      const seed = canvas as unknown as HTMLCanvasElement
      const burst = captureFrameBurst(
        { videoWidth: 640, videoHeight: 480 } as HTMLVideoElement,
        5,
        new AbortController().signal,
        undefined,
        undefined,
        undefined,
        false,
        chunk,
        [seed, seed],
      )
      await expect(burst).rejects.toBeInstanceOf(StalledCameraError)
      expect(chunk).toHaveBeenCalledTimes(1)
    } finally {
      vi.unstubAllGlobals()
    }
  })
  it('selects the clearer image even in the final window before completing the burst', async () => {
    vi.useFakeTimers()
    try {
      const video = {
        readyState: 4,
        videoWidth: 640,
        videoHeight: 480,
        get currentTime() {
          return performance.now() / 1000
        },
      } as HTMLVideoElement
      const flat = new Uint8ClampedArray(96 * 96 * 4).fill(128)
      const texture = flat.map((_, i) => (Math.floor(i / 4) % 2 ? 176 : 80))
      const ctx = {
        drawImage: vi.fn(),
        clearRect: vi.fn(),
        getImageData: () => ({ data: performance.now() === 234 ? texture : flat }),
      }
      const canvas = {
        getContext: () => ctx,
        toBlob: (resolve: (blob: unknown) => void) =>
          resolve({ size: 5, arrayBuffer: () => jpeg(performance.now()) }),
      }
      vi.stubGlobal('document', { createElement: () => canvas })
      const burst = captureFrameBurst(
        video,
        3,
        new AbortController().signal,
        undefined,
        undefined,
        { x: 0.2, y: 0.2, width: 0.4, height: 0.5 } as import('./faceBoxFit').NormalizedBox,
      )
      await vi.advanceTimersByTimeAsync(300)
      expect(await burst).toEqual(packCaptureFrames([jpeg(68), jpeg(168), jpeg(268)]))
      expect(ctx.clearRect).toHaveBeenCalledTimes(9)
      expect(ctx.drawImage.mock.calls.filter((args) => args.length === 5)).toHaveLength(4)
    } finally {
      vi.unstubAllGlobals()
      vi.useRealTimers()
    }
  })
  it('counts JPEG encoding time towards the interval between fresh frames', async () => {
    vi.useFakeTimers()
    try {
      const times: number[] = []
      const video = {
        readyState: 4,
        videoWidth: 480,
        videoHeight: 640,
        get currentTime() {
          return performance.now() / 1000
        },
      } as HTMLVideoElement
      const canvas = {
        getContext: () => ({ drawImage: () => times.push(performance.now()) }),
        toBlob: (resolve: (blob: unknown) => void) =>
          setTimeout(() => resolve({ size: 5, arrayBuffer: () => jpeg(times.length) }), 60),
      }
      vi.stubGlobal('document', { createElement: () => canvas })
      const progress = vi.fn()
      const burst = captureFrameBurst(video, 3, new AbortController().signal, undefined, progress)
      await vi.advanceTimersByTimeAsync(500)
      await burst
      expect(times).toEqual([0, 100, 200])
      expect(progress.mock.calls).toEqual([
        [1, 3],
        [2, 3],
        [3, 3],
      ])
    } finally {
      vi.unstubAllGlobals()
      vi.useRealTimers()
    }
  })
  it('waits for new JPEG pixels even when the webcam advances its clock', async () => {
    vi.useFakeTimers()
    try {
      const values = [1, 1, 2, 3]
      const video = {
        readyState: 4,
        videoWidth: 640,
        videoHeight: 480,
        get currentTime() {
          return performance.now() / 1000
        },
      } as HTMLVideoElement
      const canvas = {
        getContext: () => ({ drawImage: vi.fn() }),
        toBlob: (done: (b: unknown) => void) =>
          done({ size: 5, arrayBuffer: () => jpeg(values.shift()!) }),
      }
      vi.stubGlobal('document', { createElement: () => canvas })
      const progress = vi.fn()
      const burst = captureFrameBurst(video, 3, new AbortController().signal, undefined, progress)
      await vi.advanceTimersByTimeAsync(500)
      expect(await burst).toEqual(packCaptureFrames([jpeg(1), jpeg(2), jpeg(3)]))
      expect(progress).toHaveBeenCalledTimes(3)
    } finally {
      vi.unstubAllGlobals()
      vi.useRealTimers()
    }
  })
  it('uses big endian count and lengths and preserves JPEG data', () => {
    const bytes = packCaptureFrames([jpeg(1), jpeg(2), jpeg(3)])
    const view = new DataView(bytes)
    expect(view.getUint32(0)).toBe(3)
    expect(view.getUint32(4)).toBe(5)
    expect(Array.from(new Uint8Array(bytes, 8, 5))).toEqual([255, 216, 1, 255, 217])
    expect(view.getUint32(13)).toBe(5)
    expect(bytes.byteLength).toBe(31)
  })
  it('rejects invalid frame counts, markers and oversized input', () => {
    expect(() => packCaptureFrames([jpeg(1)])).toThrow()
    expect(() => packCaptureFrames([jpeg(1), jpeg(2), new ArrayBuffer(4)])).toThrow()
    expect(() => packCaptureFrames([jpeg(1), jpeg(2), new ArrayBuffer(512 * 1024 + 1)])).toThrow()
  })
  it('rejects capture if the local face guidance becomes invalid', () => {
    const controller = new AbortController()
    expect(() => ensureCaptureEligible(controller.signal, () => true)).not.toThrow()
    expect(() => ensureCaptureEligible(controller.signal, () => false)).toThrow(
      'Posisi wajah berubah',
    )
    controller.abort()
    expect(() => ensureCaptureEligible(controller.signal, () => true)).toThrow()
  })
  it('cancels capture delay promptly', async () => {
    const controller = new AbortController()
    const waiting = delay(5000, controller.signal)
    controller.abort()
    await expect(waiting).rejects.toBeDefined()
  })
})

it('keeps full framing and scales down large faces, including portrait cameras', () => {
  expect(captureScale(960, 720)).toBe(1)
  const close = { width: 0.4, height: 0.5 }
  expect(captureScale(800, 600, close, false, true)).toBe(1)
  expect(captureScale(800, 600, close, true, true)).toBe(1)
  expect(captureScale(800, 600, close, false)).toBe(0.8)
  expect(captureScale(1280, 720, close, false, true)).toBe(0.5)
  expect(captureScale(960, 720, { width: 0.4, height: 0.5 }, true)).toBeCloseTo(512 / 960)
  expect(captureScale(960, 720, { width: 0.1, height: 0.2 }, true)).toBe(1)
  expect(captureScale(720, 960, { width: 0.45, height: 0.5 })).toBeCloseTo(640 / 960)
  expect(captureScale(960, 720, { width: 0.12, height: 0.22 })).toBe(1)
  expect(captureScale(1280, 720, { width: 0.2, height: 0.4 })).toBeCloseTo(160 / 256)
  expect(captureScale(640, 480, { width: 0.5, height: 0.5 })).toBe(1)
  expect(captureScale(640, 480, { width: 0.5, height: 0.5 }, true)).toBe(1)
  expect(captureScale(480, 640, { width: 0.45, height: 0.6 }, true)).toBe(1)
  expect(captureScale(1920, 1080, { width: NaN, height: 0 })).toBe(0.5)
})

it('ranks a detailed crop above a flat field and gives exposure cues', () => {
  const flat = new Uint8ClampedArray(96 * 96 * 4).fill(100)
  const texture = flat.map((_, i) => (Math.floor(i / 4) % 2 ? 190 : 40))
  expect(measureDetail(texture, 96).detail).toBeGreaterThan(measureDetail(flat, 96).detail)
  expect(frameHint(measureDetail(flat, 96))).toContain('fokus')
  expect(frameHint(measureDetail(flat.fill(20), 96))).toContain('redup')
  expect(frameHint(measureDetail(flat.fill(250), 96))).toContain('terang')
})

it('streams the same binary packet, withholding the final image until validation', async () => {
  const frames = [jpeg(1), jpeg(2), jpeg(3)]
  const packed = packCaptureFrames(frames)
  const stream = burstStream(3)
  const reader = stream.body.getReader()
  stream.push(frames[0])
  stream.push(frames[1])
  const chunks: number[] = []
  for (let i = 0; i < 3; i++) chunks.push(...(await reader.read()).value!)
  expect(chunks.length).toBeLessThan(packed.byteLength)
  stream.finish(packed)
  chunks.push(...(await reader.read()).value!)
  expect((await reader.read()).done).toBe(true)
  expect(chunks).toEqual([...new Uint8Array(packed)])
})
