import { describe, expect, it, vi } from 'vitest'
import { blinkCapture } from './blinkCapture'
import { setFocus } from './webcamFocus'

function face(right: number, left = right) {
  const landmarks = Array.from({ length: 478 }, () => [0.4, 0.4])
  landmarks[133] = landmarks[263] = [0.5, 0.4]
  landmarks[145] = [0.4, 0.4 + right]
  landmarks[374] = [0.4, 0.4 + left]
  return { x: 0.2, y: 0.2, width: 0.4, height: 0.4, landmarks }
}
describe('local web guidance', () => {
  it('requires both eyelids and a fresh reopening in the same consent interval', () => {
    const spy = vi
      .spyOn(HTMLCanvasElement.prototype, 'getContext')
      .mockReturnValue({ drawImage: vi.fn() } as unknown as CanvasRenderingContext2D)
    try {
      const canvas = document.createElement('canvas')
      const { sample, reset } = blinkCapture()
      const open = face(0.03),
        shut = face(0.005)
      expect(sample(open, canvas, 0)).toBeUndefined()
      expect(sample(open, canvas, 80)).toBeUndefined()
      expect(sample(face(0.005, 0.03), canvas, 160)).toBeUndefined()
      expect(sample(open, canvas, 240)).toBeUndefined()
      sample(shut, canvas, 300)
      reset()
      expect(sample(open, canvas, 400)).toBeUndefined()
      sample(shut, canvas, 480)
      expect(sample(open, canvas, 1500)).toBeUndefined()
      sample(open, canvas, 1600)
      sample(shut, canvas, 1700)
      expect(sample(open, canvas, 1800)).toHaveLength(2)
      expect(sample(open, canvas, 1900)).toBeUndefined()
    } finally {
      spy.mockRestore()
    }
  })
  it('verifies actual focus, preserves framing and skips unsupported cameras', async () => {
    const applyConstraints = vi.fn()
    const track = {
      applyConstraints,
      getSettings: () => ({ focusMode: 'continuous' }),
      getConstraints: () => ({ width: { ideal: 640 } }),
    } as unknown as MediaStreamTrack
    expect(await setFocus(track, 300)).toBe(false)
    track.getCapabilities = () =>
      ({
        focusMode: ['manual', 'continuous'],
        focusDistance: { min: 0, max: 1023, step: 1 },
      }) as MediaTrackCapabilities
    expect(await setFocus(track, 1200)).toBe(false)
    expect(applyConstraints).not.toHaveBeenCalled()
    expect(await setFocus(track, 300)).toBe(false)
    expect(applyConstraints).toHaveBeenCalledWith({
      width: { ideal: 640 },
      advanced: [{ focusMode: 'manual', focusDistance: 300 }],
    })
    const caps = track.getCapabilities()
    track.getCapabilities = () => ({ ...caps, contrast: { min: 0, max: 20, step: 1 } })
    await setFocus(track, 300, 16)
    expect(applyConstraints).toHaveBeenLastCalledWith({
      width: { ideal: 640 },
      advanced: [{ focusMode: 'manual', focusDistance: 300 }, { contrast: 16 }],
    })
    await setFocus(track, 300, 21)
    expect(applyConstraints).toHaveBeenLastCalledWith({
      width: { ideal: 640 },
      advanced: [{ focusMode: 'manual', focusDistance: 300 }],
    })
    expect(await setFocus(track, null)).toBe(true)
  })
})
