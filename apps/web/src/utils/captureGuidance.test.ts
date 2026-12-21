import { it, expect } from 'vitest'
import {
  blinkCue,
  participantClock,
  foreground,
  cameraCue,
  captureGuidance,
  previewGuidanceText,
  retryGuidance,
} from './captureGuidance'
const box = { x: 0.35, y: 0.3, width: 0.3, height: 0.4 }
it('times retries from initial detection and re-arms only after sustained absence', () => {
  const timer = participantClock()
  timer.observe(1, 20, true)
  timer.observe(1, 900, false)
  expect(timer.observe(0, 1000, false)).toBe(false)
  expect(timer.observe(0, 1120, false)).toBe(false)
  timer.observe(1, 1900, true)
  expect(timer.start()).toBe(20)
  timer.observe(0, 2100, false)
  expect(timer.observe(0, 2600, false)).toBe(true)
  expect(timer.start()).toBeUndefined()
  timer.observe(1, 2800, true)
  expect(timer.start()).toBe(2800)
  timer.observe(2, 2900, false)
  expect(timer.start()).toBeUndefined()
  timer.observe(1, 3000, false)
  expect(timer.start()).toBeUndefined()
  timer.observe(1, 3100, true)
  timer.reset()
  expect(timer.start()).toBeUndefined()
})
it('only prompts for chin clearance near the edge without blocking a blink', () => {
  const landmarks = Array.from({ length: 478 }, () => [0.5, 0.5])
  const face = { ...box, y: 0.6, landmarks }
  expect(blinkCue(face).low).toBe(false)
  landmarks[152][1] = 0.94
  expect(blinkCue(face).text).toContain('Dagu')
  landmarks[152][1] = 0.88
  expect(blinkCue(face, true).low).toBe(true)
  landmarks[152][1] = 0.8
  expect(blinkCue(face, true).text).toContain('Kedipkan')
  expect(blinkCue(box).low).toBe(false)
})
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
  for (const reason of ['face_not_verified', 'no_face', 'frame_blurry']) {
    for (const hint of [
      retryGuidance(reason),
      retryGuidance(reason, true),
      previewGuidanceText(reason),
      cameraCue(reason),
    ])
      expect(hint).not.toMatch(/tatap|lensa dari depan/i)
  }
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
  expect(previewGuidanceText('no_roster_match')).toContain('acuan')
  expect(previewGuidanceText('no_roster_match')).not.toContain('sesi')
  expect(previewGuidanceText('face_not_verified')).toContain('belum terverifikasi')
  expect(previewGuidanceText('face_not_verified')).toContain('melihat layar')
  expect(previewGuidanceText('liveness_below_threshold')).toBe(previewGuidanceText(null))
  expect(retryGuidance('no_roster_match', true)).toContain('daftar sesi')
  expect(cameraCue('no_roster_match')).toContain('daftar sesi')
  expect(cameraCue('face_not_verified')).not.toContain('daftar sesi')
})

it('only guides the clearly separated foreground regardless of detection order', () => {
  const far = { x: 0.1, y: 0.1, width: 0.1, height: 0.12 }
  const picked = foreground([far, box], 4 / 3)
  expect(picked.targets).toEqual([box])
  expect(picked.overlay.map((f) => f.role)).toEqual(['background', 'primary'])
  expect(foreground([box, { ...far, x: 0.4, y: 0.4 }], 4 / 3).targets).toHaveLength(2)
  expect(foreground([box, { ...box, x: 0.02 }], 9 / 16).targets).toHaveLength(2)
})

it('distinguishes mesh padding from a clipped face and allows a stable off-center face', () => {
  const g = captureGuidance()
  const f = { ...box, x: 0, landmarks: Array.from({ length: 478 }, () => [0.1, 0.4]) }
  expect(g.update([f], 0)).toContain('tengah')
  for (const t of [300, 600, 900]) g.update([f], t)
  expect(g.update([f], 1100)).toBe('')
  f.landmarks[0] = [0, 0.4]
  expect(g.update([f], 1150)).toContain('tengah')
})

it('distinguishes a clipped chin or forehead from a face that fills the frame', () => {
  const g = captureGuidance()
  const landmarks = Array.from({ length: 478 }, () => [0.5, 0.7])
  const f = { ...box, y: 0.53, height: 0.47, landmarks }
  landmarks.fill([0.5, 1], 0, 4)
  expect(g.update([f], 0)).toContain('Dagu')
  expect(g.update([f], 1200)).toContain('Naikkan')
  landmarks[4] = [0.5, 0]
  expect(g.update([{ ...f, y: 0, height: 1 }], 1300)).toContain('Mundur')
  landmarks.fill([0.5, 0.3], 0, 4)
  expect(g.update([{ ...f, y: 0 }], 1400)).toContain('Turunkan')
  expect(g.update([box], 1500)).toContain('Tahan')
  expect(g.update([box], 1800)).toBe('')
})
