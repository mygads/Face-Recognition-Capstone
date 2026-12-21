import type { OverlayFace } from './faceBoxFit'

type Eyes = [number, number]

function eyes(face: OverlayFace, aspect: number): Eyes | undefined {
  const pts = face.landmarks
  if (!pts || pts.length < 400) return
  const d = (i: number, j: number) =>
    Math.hypot((pts[i][0] - pts[j][0]) * aspect, pts[i][1] - pts[j][1])
  const values: Eyes = [d(159, 145) / d(33, 133), d(386, 374) / d(362, 263)]
  if (values.every(Number.isFinite)) return values
}

// Local guidance only. The private AI service recomputes motion from the JPEGs.
export function blinkCapture() {
  let first: { eyes: Eyes; frame: HTMLCanvasElement; at: number } | undefined
  let shut: { eyes: Eyes; frame: HTMLCanvasElement; at: number } | undefined
  function reset() {
    first = shut = undefined
  }
  function sample(face: OverlayFace, source: HTMLCanvasElement, now: number) {
    const value = eyes(face, source.width / source.height)
    if (!value || (first && now - first.at > 1800) || (shut && now - shut.at > 900)) {
      reset()
      return
    }
    const copy = () => {
      const frame = document.createElement('canvas')
      frame.width = source.width
      frame.height = source.height
      frame.getContext('2d')!.drawImage(source, 0, 0)
      return { eyes: value, frame, at: now }
    }
    if (first && value.every((v, i) => v < first!.eyes[i] * 0.5)) {
      if (!shut || Math.max(...value) < Math.max(...shut.eyes)) shut = copy()
    } else if (first && shut) {
      if (value.every((v, i) => v > shut!.eyes[i] * 2 && v >= first!.eyes[i] * 0.75)) {
        const frames = [first.frame, shut.frame]
        reset()
        return frames
      }
    } else if (
      !first ||
      (now - first.at >= 160 && Math.min(...value) >= Math.min(...first.eyes) * 0.9)
    ) {
      first = copy()
    }
  }
  return { sample, reset }
}
