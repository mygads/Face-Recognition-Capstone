import { describe, expect, it } from 'vitest'
import {
  captureScale,
  delay,
  ensureCaptureEligible,
  packCaptureFrames,
} from './browserCaptureFrames'

function jpeg(value: number): ArrayBuffer {
  return new Uint8Array([255, 216, value, 255, 217]).buffer
}

describe('browser capture binary framing', () => {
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

it('keeps full framing and only scales down large faces after blur, including portrait cameras', () => {
  expect(captureScale(960, 720)).toBe(1)
  expect(captureScale(720, 960, { width: 0.45, height: 0.5 })).toBeCloseTo(640 / 960)
  expect(captureScale(960, 720, { width: 0.12, height: 0.22 })).toBe(1)
  expect(captureScale(1280, 720, { width: 0.2, height: 0.4 })).toBeCloseTo(160 / 256)
  expect(captureScale(640, 480, { width: 0.5, height: 0.5 })).toBe(1)
  expect(captureScale(1920, 1080, { width: NaN, height: 0 })).toBe(0.5)
})
