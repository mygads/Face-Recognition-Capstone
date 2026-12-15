# Status operasional dan penerimaan

Audit: 11 Desember 2026, 00:10 WIB. Runtime dan GitHub main saat pengukuran:
`66e54f5cfce223dba8f48dec8780c0ac9c23e21e`. Pengukuran melalui Genfity MCP
(home-admin SSH), tanpa mengambil frame atau identitas peserta.

Untuk hasil pengujian lokal 15 Desember dan perubahan penghitung galat,
lihat [audit capstone](audit-capstone.md). Angka berikut tetap merujuk
pada versi pilot 11 Desember.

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

**Cakupan penerimaan Capstone: AI_EDGE dan AI_WEB_CENTRAL.**

Pembaruan 11 Desember 2026: tim melaporkan kedua profil utama telah diuji
bersama mitra dan berfungsi. AI Edge menggunakan PC Lenovo All-in-One
Intel Core i3 dengan kamera bawaan milik mitra. Web Central menggunakan
home server Ubuntu (Intel Core i5-10500, 6 core/12 thread, RAM host 14 GiB,
alokasi aplikasi 4 CPU/6 GiB). Spesifikasi detail PC mitra, tanggal kegiatan,
checklist per skenario, dan foto kegiatan dicatat pada dokumen penerimaan
terpisah. Profil STB (AI_CENTRAL) belum termasuk penerimaan saat ini.

Pemilik menyampaikan load test telah dicoba dan berjalan baik pada
11 Desember 2026. Jumlah kamera, durasi, metrik dan artefak pengukuran belum
diberikan, sehingga tidak dicatat sebagai benchmark independen.

| Gate | Status | Tindak lanjut |
| --- | --- | --- |
| Ketersediaan runtime | Lulus pada snapshot | Monitoring berkala dan uji pemulihan |
| CI software rilis | Lulus (PR #13) | Ulangi pada perubahan kode |
| Kamera fisik dan kualitas | Dilaporkan berfungsi oleh tim | Rincian kondisi dan bukti lapangan dikelola terpisah |
| Recognition dan liveness | Dilaporkan berfungsi pada uji lapangan | Angka akurasi dan rincian percobaan belum tersedia di repository |
| Load test | Dilaporkan aman oleh pemilik | Simpan jumlah kamera, durasi, p50/p95 dan error bila tersedia |
| Backup otomatis pilot kosong | Dinonaktifkan atas arahan pemilik | Tidak dijadwalkan lagi; arsip yang ada dipertahankan |
| AI Edge di PC mitra | Dilaporkan berfungsi oleh tim | Arsipkan checklist dan foto kegiatan |
| AI Central / STB | Di luar cakupan penerimaan | Belum divalidasi pada perangkat mitra |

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
