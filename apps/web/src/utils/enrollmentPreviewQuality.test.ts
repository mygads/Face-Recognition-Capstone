import { describe, expect, it } from 'vitest'
import { measurePreviewPixels, previewChecks } from './enrollmentPreviewQuality'

const box = { x: 0.25, y: 0.2, width: 0.5, height: 0.6 }

describe('local enrollment guidance', () => {
  it('distinguishes dark, bright, blur and movement without asserting server acceptance', () => {
    const dark = previewChecks(box, 640, 480, { brightness: 20, sharpness: 5 }, null, 500)
    expect(dark[1].label).toContain('Terlalu gelap')
    expect(dark[2].tone).toBe('adjust')
    const bright = previewChecks(
      box,
      640,
      480,
      { brightness: 240, sharpness: 90 },
      { box: { ...box, x: 0.1 }, at: 500 },
      1000,
    )
    expect(bright[1].label).toContain('Terlalu terang')
    expect(bright[3].label).toContain('bergerak')
  })
  it('reports small or clipped faces and unavailable metrics', () => {
    expect(previewChecks({ ...box, width: 0.06 }, 640, 480, null, null, 100)[0].label).toContain(
      'Dekatkan',
    )
    const clipped = previewChecks({ ...box, x: 0 }, 640, 480, null, null, 100)
    expect(clipped[0].tone).toBe('adjust')
    expect(clipped[1].tone).toBe('pending')
  })
  it('measures a flat synthetic crop as dark and not sharp', () => {
    expect(measurePreviewPixels(new Uint8ClampedArray(4 * 4 * 4).fill(20), 4, 4)).toEqual({
      brightness: 20,
      sharpness: 0,
    })
    expect(measurePreviewPixels(new Uint8ClampedArray(0), 4, 4)).toBeNull()
  })
})
