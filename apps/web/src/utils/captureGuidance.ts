import type { NormalizedBox } from './faceBoxFit'

// Visual guidance only. Server-side identity and quality gates remain mandatory.
export function captureGuidance() {
  let anchor: NormalizedBox | undefined
  let since = 0
  let last = 0
  function reset() {
    anchor = undefined
  }
  function update(faces: NormalizedBox[], now: number) {
    if (faces.length !== 1) {
      reset()
      return faces.length ? 'Pastikan hanya satu wajah terlihat.' : 'Arahkan wajah ke kamera.'
    }
    const { x, y, width, height } = faces[0]!
    const cx = x + width / 2
    const cy = y + height / 2
    if (x <= 0 || y <= 0 || x + width >= 1 || y + height >= 1) {
      reset()
      return 'Mundur sedikit agar seluruh wajah terlihat.'
    }
    if (Math.abs(cx - 0.5) > 0.23 || Math.abs(cy - 0.5) > 0.25) {
      reset()
      return 'Geser wajah ke tengah layar.'
    }
    if (
      !anchor ||
      now - last > 500 ||
      Math.abs(cx - anchor.x) > width * 0.12 ||
      Math.abs(cy - anchor.y) > height * 0.12 ||
      Math.abs(width - anchor.width) > width * 0.16 ||
      Math.abs(height - anchor.height) > height * 0.16
    ) {
      anchor = { x: cx, y: cy, width, height }
      since = now
    }
    last = now
    return now - since >= 240 ? '' : 'Tahan posisi sebentar.'
  }
  return { update, reset }
}

export function retryGuidance(reason?: string | null, automatic = false) {
  if (automatic) {
    switch (reason) {
      case 'frame_blurry':
        return 'Gambar buram. Tahan posisi untuk pemindaian ulang otomatis.'
      case 'face_too_small':
        return 'Mendekat sedikit. Kamera akan memindai ulang.'
      case 'multiple_faces':
        return 'Kamera akan memindai ulang saat satu orang terlihat.'
      case 'lighting_out_of_range':
        return 'Cari cahaya merata. Kamera akan memindai ulang.'
      case 'no_face':
        return 'Kembali ke tengah kamera untuk dipindai ulang.'
      default:
        return 'Tatap lensa untuk dipindai ulang. Jika tetap gagal, minta bantuan petugas.'
    }
  }
  switch (reason) {
    case 'face_too_small':
      return 'Wajah terlalu jauh. Mendekatlah lalu coba lagi.'
    case 'frame_blurry':
      return 'Gambar buram. Bersihkan lensa dan tahan posisi saat memindai.'
    case 'lighting_out_of_range':
      return 'Atur pencahayaan agar wajah terlihat merata.'
    case 'multiple_faces':
      return 'Pastikan hanya satu orang terlihat di kamera.'
    case 'no_face':
      return 'Wajah belum terlihat. Tatap kamera dan coba lagi.'
    case 'face_not_verified':
      return 'Wajah belum terverifikasi. Tatap lensa dari depan dengan wajah terang merata. Jika tetap gagal, minta bantuan petugas.'
    default:
      return 'Wajah belum terverifikasi. Atur posisi dan coba lagi.'
  }
}
