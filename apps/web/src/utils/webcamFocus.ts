// ImageCapture extensions are optional, even on desktop browsers.
type FocusCapabilities = MediaTrackCapabilities & {
  focusMode?: string[]
  focusDistance?: { min: number; max: number; step: number }
}

export function focusRange(track: MediaStreamTrack) {
  const caps = track.getCapabilities?.() as FocusCapabilities | undefined
  const range = caps?.focusDistance
  if (
    !caps?.focusMode?.includes('manual') ||
    !caps.focusMode.includes('continuous') ||
    !range ||
    !Number.isFinite(range.min) ||
    !Number.isFinite(range.max) ||
    !Number.isFinite(range.step) ||
    range.step <= 0 ||
    range.max <= range.min
  )
    return
  return range
}

export async function setFocus(track: MediaStreamTrack, distance: number | null) {
  const range = focusRange(track)
  if (
    !range ||
    (distance !== null &&
      (!Number.isFinite(distance) || distance < range.min || distance > range.max))
  )
    return false
  const target =
    distance === null
      ? { focusMode: 'continuous' }
      : { focusMode: 'manual', focusDistance: distance }
  await track.applyConstraints({
    ...track.getConstraints?.(),
    advanced: [target as MediaTrackConstraintSet],
  })
  const actual = track.getSettings() as MediaTrackSettings & {
    focusMode?: string
    focusDistance?: number
  }
  return (
    actual.focusMode === target.focusMode &&
    (distance === null ||
      (actual.focusDistance !== undefined &&
        Math.abs(actual.focusDistance - distance) <= range.step / 2))
  )
}
