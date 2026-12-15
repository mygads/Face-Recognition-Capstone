import { describe, expect, it, vi } from 'vitest'
import {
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
  expect(captureScale(960, 720, { width: 0.4, height: 0.5 }, true)).toBeCloseTo(512 / 960)
  expect(captureScale(960, 720, { width: 0.1, height: 0.2 }, true)).toBe(1)
  expect(captureScale(720, 960, { width: 0.45, height: 0.5 })).toBeCloseTo(640 / 960)
  expect(captureScale(960, 720, { width: 0.12, height: 0.22 })).toBe(1)
  expect(captureScale(1280, 720, { width: 0.2, height: 0.4 })).toBeCloseTo(160 / 256)
  expect(captureScale(640, 480, { width: 0.5, height: 0.5 })).toBe(1)
  expect(captureScale(1920, 1080, { width: NaN, height: 0 })).toBe(0.5)
})
