import { it, expect } from 'vitest'
import { captureGuidance, retryGuidance } from './captureGuidance'
const box = { x: 0.35, y: 0.3, width: 0.3, height: 0.4 }
it('waits for a stable face and resets after motion, a second person or a gap', () => {
  const g = captureGuidance()
  expect(g.update([box], 0)).toBeTruthy()
  expect(g.update([box], 250)).toBe('')
  expect(g.update([{ ...box, x: 0.46 }], 260)).toBeTruthy()
  expect(g.update([box, box], 300)).toBeTruthy()
  expect(g.update([box], 600)).toBeTruthy()
  expect(g.update([box], 1000)).toBe('')
  expect(g.update([box], 2000)).toBeTruthy()
  expect(g.update([{ ...box, x: 0 }], 2300)).toContain('Mundur')
  expect(g.update([{ ...box, x: 0.05 }], 2600)).toContain('tengah')
})
it('only displays safe capture guidance', () => {
  expect(retryGuidance('frame_blurry')).toContain('buram')
  expect(retryGuidance('multiple_faces')).toContain('satu orang')
  expect(retryGuidance('face_not_verified')).toContain('petugas')
  expect(retryGuidance('liveness')).toBe(retryGuidance(null))
})
