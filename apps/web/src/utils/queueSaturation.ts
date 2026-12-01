export type QueueSaturationState = 'full' | 'available' | 'stale' | 'unknown'

export const FULL_QUEUE_GUIDANCE =
  'Antrean penuh. Gunakan presensi manual jika kehadiran belum tercatat di Core.'

export const queueSaturationLabel: Record<QueueSaturationState, string> = {
  full: 'Antrean penuh',
  available: 'Antrean belum penuh',
  stale: 'Laporan kapasitas antrean kedaluwarsa',
  unknown: 'Kapasitas antrean belum dilaporkan',
}

// Earlier Core versions only exposed delivery counts. Counts don't establish the
// configured Edge capacity; missing and unrecognized states must stay unknown.
export function queueSaturationState(device: object): QueueSaturationState {
  const state = 'queue_saturation_state' in device ? device.queue_saturation_state : undefined
  return state === 'full' || state === 'available' || state === 'stale' ? state : 'unknown'
}
