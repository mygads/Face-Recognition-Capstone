import type { NormalizedBox, OverlayFace } from './faceBoxFit'

// Keep timing across an automatic retry, never keep an image or identity.
// Two dropped mesh frames at 15 fps are too short to signal a new student.
export function participantClock() {
  let first: number | undefined
  let emptySince: number | undefined
  function reset() {
    first = emptySince = undefined
  }
  function observe(count: number, now: number, scanningEnabled: boolean) {
    if (count === 0) {
      emptySince ??= now
      if (now - emptySince < 500) return false
      first = undefined
      return true
    }
    emptySince = undefined
    if (count !== 1) first = undefined
    else if (scanningEnabled) first ??= now
    return false
  }
  return { reset, observe, start: () => first }
}

// Visual guidance only. Server-side identity and quality gates remain mandatory.
export function captureGuidance() {
  let anchor: NormalizedBox | undefined
  let since = 0
  let last = 0
  function reset() {
    anchor = undefined
  }
  function update(faces: OverlayFace[], now: number, aspect = 4 / 3) {
    if (faces.length !== 1) {
      reset()
      return faces.length ? 'Pastikan hanya satu wajah terlihat.' : 'Arahkan wajah ke kamera.'
    }
    const { x, y, width, height } = faces[0]!
    const cx = x + width / 2
    const cy = y + height / 2
    // Mesh boxes include padding. Only reject a genuinely clipped contour.
    const edge = x <= 0 || y <= 0 || x + width >= 1 || y + height >= 1
    const points = faces[0]!.landmarks
    if (
      edge &&
      (!points ||
        points.length < 400 ||
        points.some(([px, py]) => px <= 0 || px >= 1 || py <= 0 || py >= 1))
    ) {
      reset()
      if (points && points.length >= 400) {
        const top = points.some(([, py]) => py <= 0)
        const bottom = points.some(([, py]) => py >= 1)
        const left = points.some(([px]) => px <= 0)
        const right = points.some(([px]) => px >= 1)
        if (!(top && bottom) && !(left && right)) {
          if (bottom) return 'Dagu terpotong. Naikkan posisi wajah sedikit.'
          if (top) return 'Dahi terpotong. Turunkan posisi wajah sedikit.'
          return 'Geser wajah ke tengah layar.'
        }
      }
      return 'Mundur sedikit agar seluruh wajah terlihat.'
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
      if (Math.abs(cx - 0.5) > 0.23 || Math.abs(cy - 0.5) > 0.25)
        return 'Geser wajah ke tengah layar.'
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
        return 'Pastikan seluruh wajah terlihat. Jika tetap gagal, minta bantuan petugas.'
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
      return 'Wajah belum terlihat. Geser ke tengah layar dan coba lagi.'
    case 'face_not_verified':
      return 'Wajah belum terverifikasi. Pastikan wajah terlihat utuh dan terang merata. Jika tetap gagal, minta bantuan petugas.'
    default:
      return 'Wajah belum terverifikasi. Atur posisi dan coba lagi.'
  }
}

// Show guidance for the actual contour, never the padded mesh box. Keep
// sampling while the user adjusts, without adding a gaze or pose requirement.
export function blinkCue(face: OverlayFace, nearBottom = false) {
  const chin = face.landmarks?.[152]?.[1]
  const low = chin !== undefined && chin > (nearBottom ? 0.85 : 0.9)
  return {
    low,
    text: low
      ? 'Dagu dekat tepi bawah. Duduk lebih tegak, lalu kedip perlahan.'
      : 'Kedipkan kedua mata perlahan, lalu buka kembali.',
  }
}

// Staff preview uses the operator's gallery independently of attendance sessions.
export function previewGuidanceText(reason?: string | null) {
  switch (reason) {
    case 'no_roster_match':
      return 'Belum cocok dengan acuan yang tersedia. Periksa kelas dan acuan siswa.'
    case 'frame_blurry':
      return 'Gambar buram. Tahan posisi sebentar agar kamera fokus.'
    case 'face_too_small':
      return 'Wajah terlalu jauh. Mendekat sedikit.'
    case 'lighting_out_of_range':
      return 'Atur cahaya agar wajah terlihat merata.'
    case 'multiple_faces':
      return 'Pastikan hanya satu wajah di depan kamera.'
    case 'no_face':
      return 'Wajah belum terlihat jelas. Geser ke tengah layar.'
    case 'face_not_verified':
      return 'Identitas belum terverifikasi. Anda tetap bisa melihat layar. Ikuti panduan pada video.'
    default:
      return 'Identitas belum terverifikasi. Pastikan wajah terlihat utuh dan tahan posisi sebentar.'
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
      return 'Tahan posisi · Memindai ulang otomatis'
  }
}

// Visual approximation of recognition-core. The server sees the whole frame.
export function foreground(faces: OverlayFace[], aspect: number) {
  if (faces.length < 2) return { overlay: faces, targets: faces }
  const size = (f: OverlayFace) => Math.min(f.width * aspect, f.height)
  const primary = faces.reduce((a, b) => (size(a) >= size(b) ? a : b))
  const separate = faces.every((f) => {
    if (f === primary) return true
    const dx = Math.min(primary.x + primary.width, f.x + f.width) - Math.max(primary.x, f.x)
    const dy = Math.min(primary.y + primary.height, f.y + f.height) - Math.max(primary.y, f.y)
    const smaller = Math.min(primary.width * primary.height, f.width * f.height)
    return size(primary) >= 1.8 * size(f) && Math.max(dx, 0) * Math.max(dy, 0) < smaller / 2
  })
  return {
    overlay: faces.map((f) => ({
      ...f,
      role: !separate ? 'ambiguous' : f === primary ? 'primary' : 'background',
    })),
    targets: separate ? [primary] : faces,
  }
}
