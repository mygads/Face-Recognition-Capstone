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
| Backup pilot terjadwal | failed; helper hanya menerima pilot kosong nonaktif |

Counter di atas bukan jumlah siswa, bukan tingkat akurasi dan bukan hasil
benchmark terkontrol. Processed tidak berarti matched. Error 23,81% adalah
proporsi permintaan internal yang tercatat sejak pool aktif; penyebab spesifik
belum ditetapkan. Latensi belum termasuk capture, jaringan browser dan commit
database. Nol pada kategori liveness/matching tidak membuktikan semua peserta
lolos karena proses dapat berhenti sebelum tahap tersebut.

## Keputusan penerimaan

**Pilot terbatas aktif; penerimaan produksi belum lengkap.**

| Gate | Status | Tindak lanjut |
| --- | --- | --- |
| Ketersediaan runtime | Lulus pada snapshot | Monitoring berkala dan uji pemulihan |
| CI software rilis | Lulus (PR #13) | Ulangi pada perubahan kode |
| Kamera fisik dan kualitas | Belum lulus penerimaan | Uji kondisi cahaya/posisi dan capture nyata berizin |
| Recognition dan liveness | Belum tervalidasi representatif | Holdout lokal, FAR/FRR, uji anti-spoof berizin |
| Kapasitas 1–16 kamera | Belum terbukti | Load nyata, end-to-end p50/p95 |
| Backup/restore data berisi peserta | Terhambat | Tetapkan backup terenkripsi, key custody, off-host restore dan retensi |
| PC lab / STB | MANUAL HARDWARE TEST REQUIRED | Uji perangkat target, jaringan dan power recovery |

Jangan menghapus data, menurunkan threshold, membuka endpoint internal, atau
menonaktifkan liveness untuk mendapatkan status hijau. Gunakan presensi manual
bila verifikasi tidak dapat dilakukan. Lihat [panduan Web Central](ai-web-central.md),
[keamanan](security-and-privacy.md), [pengujian](pengujian.md), dan
[backlog](backlog.md).

## Pemeliharaan

Monitoring yang terpasang sebelumnya tidak menampilkan rejection_counts,
sedangkan skrip pada main menampilkannya. Sinkronkan skrip monitor melalui
rilis terkontrol. Jangan menggunakan helper backup pilot kosong untuk data
berisi peserta dengan menghapus guard-nya. Backup terjadwal memerlukan
kebijakan pemulihan yang sesuai; kesehatan database bukan pengganti backup.

Riwayat bukti sebelum audit ini tersimpan di
[arsip Web Central](archive/ai-web-central-history-20261205.md) dan Git.
