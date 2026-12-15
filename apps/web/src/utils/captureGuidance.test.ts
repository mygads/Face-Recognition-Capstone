import { it, expect } from 'vitest'
import { cameraCue, captureGuidance, retryGuidance } from './captureGuidance'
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

it('suggests distance on portrait and landscape without locking out a steady subject', () => {
  for (const ratio of [9 / 16, 16 / 9]) {
    const g = captureGuidance()
    const far = { x: 0.45, y: 0.45, width: 0.1, height: 0.1 }
    expect(g.update([far], 0, ratio)).toContain('Mendekat')
    expect(g.update([far], 450, ratio)).toContain('Mendekat')
    g.update([far], 800, ratio)
    expect(g.update([far], 1000, ratio)).toBe('')
    expect(g.update([{ x: 0.05, y: 0.05, width: 0.9, height: 0.9 }], 1100, ratio)).toContain(
      'Mundur',
    )
  }
})
it('does not claim that a student is unregistered', () => {
  expect(retryGuidance('no_roster_match', true)).toContain('daftar sesi')
  expect(cameraCue('no_roster_match')).toContain('daftar sesi')
  expect(cameraCue('face_not_verified')).not.toContain('daftar sesi')
})
