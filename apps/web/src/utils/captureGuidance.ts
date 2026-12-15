import type { NormalizedBox } from './faceBoxFit'

// Visual guidance only. Server-side identity and quality gates remain mandatory.
export function captureGuidance() {
  let anchor: NormalizedBox | undefined
  let since = 0
  let last = 0
  function reset() {
    anchor = undefined
  }
  function update(faces: NormalizedBox[], now: number, aspect = 4 / 3) {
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
    // Suggest distance during settling, without blocking valid higher-resolution captures.
    const span = Math.min(width * Math.max(1, aspect), height * Math.max(1, 1 / aspect))
    if (now - since < 950) {
      if (span < 0.2) return 'Mendekat sedikit ke kamera.'
      if (span > 0.8) return 'Mundur sedikit dari kamera.'
    }
    return now - since >= 240 ? '' : 'Tahan posisi sebentar.'
  }
  return { update, reset }
}

export function retryGuidance(reason?: string | null, automatic = false) {
  if (reason === 'no_roster_match')
    return 'Wajah belum cocok dengan daftar sesi ini. Minta petugas memeriksa kelas dan acuan wajah.'
  if (automatic) {
    switch (reason) {
      case 'frame_blurry':
        return 'Gambar buram saat dipotret. Tahan posisi agar kamera fokus. Pemindaian ulang otomatis.'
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

export function cameraCue(reason?: string | null) {
  switch (reason) {
    case 'no_roster_match':
      return 'Belum cocok dengan daftar sesi'
    case 'frame_blurry':
      return 'Tahan posisi agar kamera fokus'
    case 'face_too_small':
      return 'Mendekat sedikit'
    case 'lighting_out_of_range':
      return 'Hadapkan wajah ke arah cahaya'
    default:
      return 'Tatap lensa · Memindai ulang otomatis'
  }
}
