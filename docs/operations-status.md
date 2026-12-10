# Status operasional dan penerimaan

Audit: 11 Desember 2026, 00:10 WIB. Runtime dan GitHub main saat pengukuran:
`66e54f5cfce223dba8f48dec8780c0ac9c23e21e`. Pengukuran melalui Genfity MCP
(home-admin SSH), tanpa mengambil frame atau identitas peserta.

## Snapshot pilot Web Central

| Pemeriksaan | Hasil |
| --- | --- |
| Core API, AI, web, PostgreSQL | 4/4 healthy, tidak OOM, restart count 0 |
| Aktivasi capture | true |
| HTTPS /health | 200 |
| Inferensi | ready, 2 worker |
| RAM | sekitar 525 MiB dari batas 6144 MiB |
| Permintaan inferensi kumulatif | 42: 32 processed, 0 busy, 10 error |
| Latensi inferensi internal | p50 185,61 ms; p95 313,90 ms (32 sampel) |
| Total internal | p50 195,72 ms; p95 331,04 ms (42 sampel) |
| Penolakan terklasifikasi | 22 capture quality, 3 consensus, 0 kategori lain |
| Backup pilot terjadwal | Saat snapshot awal: failed (helper khusus pilot kosong); kini dinonaktifkan |

Counter di atas bukan jumlah siswa, bukan tingkat akurasi dan bukan hasil
benchmark terkontrol. Processed tidak berarti matched. Error 23,81% adalah
proporsi permintaan internal yang tercatat sejak pool aktif; penyebab spesifik
belum ditetapkan. Latensi belum termasuk capture, jaringan browser dan commit
database. Nol pada kategori liveness/matching tidak membuktikan semua peserta
lolos karena proses dapat berhenti sebelum tahap tersebut.

## Keputusan penerimaan

**Pilot aktif. Pengujian lapangan ditangani pemilik proyek.**

Pemilik menyampaikan load test telah dicoba dan berjalan baik pada
11 Desember 2026. Jumlah kamera, durasi, metrik dan artefak pengukuran belum
diberikan, sehingga tidak dicatat sebagai benchmark independen.

| Gate | Status | Tindak lanjut |
| --- | --- | --- |
| Ketersediaan runtime | Lulus pada snapshot | Monitoring berkala dan uji pemulihan |
| CI software rilis | Lulus (PR #13) | Ulangi pada perubahan kode |
| Kamera fisik dan kualitas | Pengujian lanjutan oleh pemilik | Uji kondisi cahaya/posisi dan capture nyata berizin |
| Recognition dan liveness | Pengujian lanjutan oleh pemilik | Catat hasil validasi representatif dan pengujian berizin |
| Load test | Dilaporkan aman oleh pemilik | Simpan jumlah kamera, durasi, p50/p95 dan error bila tersedia |
| Backup otomatis pilot kosong | Dinonaktifkan atas arahan pemilik | Tidak dijadwalkan lagi; arsip yang ada dipertahankan |
| PC lab / STB | MANUAL HARDWARE TEST REQUIRED | Uji perangkat target, jaringan dan power recovery |

Jangan menghapus data, menurunkan threshold, membuka endpoint internal, atau
menonaktifkan liveness untuk mendapatkan status hijau. Gunakan presensi manual
bila verifikasi tidak dapat dilakukan. Lihat [panduan Web Central](ai-web-central.md),
[keamanan](security-and-privacy.md), [pengujian](pengujian.md), dan
[backlog](backlog.md).

## Pemeliharaan

Pada 11 Desember 2026 skrip monitoring terpasang disinkronkan dengan
repository, checksum cocok, dan service monitoring berhasil dijalankan
(Result=success, ExecMainStatus=0). Timer monitoring tetap aktif setiap lima
menit. Timer backup pilot kosong dinonaktifkan dan tidak lagi terjadwal atas
arahan pemilik. Arsip dan database tidak dihapus. Pemulihan otomatis data
berisi peserta belum tersedia; untuk penggunaan resmi, kelola pemulihan
dan kunci sesuai kebijakan sekolah. Tidak ada perubahan model, threshold,
liveness, izin biometrik, atau catatan presensi dalam pemeliharaan ini.

Riwayat bukti sebelum audit ini tersimpan di
[arsip Web Central](archive/ai-web-central-history-20261205.md) dan Git.
