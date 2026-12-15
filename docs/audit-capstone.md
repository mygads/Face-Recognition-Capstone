# Audit capstone · 15 Desember 2026

Basis GitHub main `9ff0886a`. Tiga commit sejak `66e54f5c` hanya mengubah
dokumentasi. Tim melaporkan AI_EDGE dan AI_WEB_CENTRAL berfungsi pada
[uji mitra](operations-status.md). AI_CENTRAL dengan STB masih berupa konsep
dengan kode parsial, belum diuji pada perangkat mitra dan tidak dipakai dalam capstone.

## Temuan dan tindak lanjut

1. **Galat internal Web Central.** Pada 11 Desember tercatat 10 galat dari
   42 permintaan internal. [Core](../apps/api/src/presensi_api/browser_capture_service.py)
   dapat mengulang permintaan saat galeri belum ada di cache. Satu percobaan
   pengguna bisa menghasilkan respons 409 lalu sukses. Penyebab 10 kasus
   lama tidak dapat direkonstruksi dari penghitung total.
   [AI Service](../apps/ai-service/src/presensi_ai_service/browser_inference.py)
   dan [monitor](../scripts/monitor-web-central.py) kini merinci `error_counts`
   untuk `gallery_missing`, `model_version_mismatch`, `invalid_burst`,
   `inference_timeout` dan `other`. Versi lama menghasilkan ringkasan null.
   Data ini tersedia setelah pembaruan layanan dan monitor. Cocokkan dengan
   hasil akhir dari Core sebelum menghitung tingkat kegagalan presensi.
2. **Kualitas tangkapan.** Pilot mencatat 22 penolakan kualitas dan 3
   penolakan konsensus. Uji posisi, fokus dan pencahayaan per kamera.
   Ukur percobaan ulang per peserta dengan ambang tetap.
3. **Antrean.** Untuk Web Central, uji satu lalu dua kamera serentak di server
   sasaran sebelum menambah beban. Catat respons sibuk, percobaan ulang,
   waktu hingga konfirmasi Core dan jumlah catatan unik. Untuk Edge, ukur
   juga waktu baca webcam, pengiriman antrean dan pemulihan saat jaringan putus.

## Pengukuran lokal dengan input sintetis

Windows, Ryzen 5 5600U, Python 3.14.3, ONNX Runtime 1.32.0. Setiap burst
memproses lima JPEG sintetis 640 × 480. Harness memaksa tahap liveness dan
SFace pada potongan sintetis, dengan 40 entri galeri dan dua worker.
Pengukuran kedua setelah startup Docker, lima putaran per tingkat beban.
Persentil sampel kecil bersifat indikatif.

| Pengirim bersamaan | Burst | Komputasi p50 (ms) | Antrean p95 (ms) | Total lokal p95 (ms) |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 5 | 733 | 0,12 | 988 |
| 2 | 10 | 1.264 | 0,13 | 1.401 |
| 4 | 20 | 1.245 | 1.407 | 2.680 |
| 8 | 40 | 1.267 | 4.256 | 5.425 |
| 16 | 80 | 1.292 | 9.179 | 10.378 |

Untuk satu pengirim, p95 ekstraksi fitur 478 ms, deteksi 275 ms dan
pencocokan galeri 2,58 ms. Persentil tiap tahap dihitung terpisah.
Prioritaskan pengukuran ekstraksi dan antrean sebelum mengganti pencarian
galeri. Harness mengantrekan semua pekerjaan tanpa batas waktu admission
layanan. Kamera, HTTP, retry dan commit database tidak diukur.

Jalankan dari root setelah memasang dependensi inferensi dan model lokal.

```powershell
$env:PYTHONPATH = "libs/recognition-core/src"
py -3 tests/ai-benchmark/capacity_benchmark.py --models models/weights --gallery-size 40 --workers 2 --rounds 5
```

## Implementasi dan pengukuran tambahan pada 15 Desember

### AI_EDGE

Agent kini menyiapkan matriks galeri sekali dan mengambil dua identitas
berbeda dengan skor tertinggi. Saat isi galeri sesi berubah, agent
menghapus bukti temporal sebelumnya, termasuk saat preview mati. Pengubahan
ukuran frame memakai rasio vertikal aktual setelah pembulatan tinggi.

Pada laptop yang sama, uji 100 probe sintetis per ukuran galeri (128 dimensi,
tiga template per identitas, seed 2026) menghasilkan urutan dua identitas
teratas yang sama. Median waktu pencocokan 120 template turun dari 1,244
menjadi 0,126 ms dan 600 template dari 6,583 menjadi 0,311 ms. Ini hanya
mengukur pencocokan setelah persiapan matriks. Dampak pada keseluruhan
presensi masih harus diukur dengan webcam.

### AI_WEB_CENTRAL di home server

Snapshot sebelum uji mencatat empat container sehat, tanpa restart atau OOM.
Semua enam sesi sudah ditutup. Empat permintaan selesai dengan penolakan
kualitas dan dua galat internal belum terklasifikasi. Versi aktif saat itu
`66e54f5c`. Jangan menafsirkan sampel ini sebagai tingkat keberhasilan siswa.

Pengujian terisolasi memakai container tanpa jaringan eksternal, model
read-only, batas 2,5 CPU dan 3 GiB RAM, satu thread per pustaka komputasi
(ORT, OpenBLAS, OMP, MKL), tiga putaran. Tidak mengakses database presensi.

| Pengirim | Komputasi + antrean p95 (ms) | HTTP p95 dengan retry, 2 worker (ms) | HTTP p95 dengan retry, 3 worker (ms) |
| ---: | ---: | ---: | ---: |
| 1 | 221 | 80 | 80 |
| 2 | 251 | 94 | 154 |
| 4 | 533 | 168 | 201 |
| 8 | 974 | 1.408 | 320 |
| 16 | 1.951 | 1.395 | 1.325 |

Kolom komputasi memakai [capacity_benchmark.py](../tests/ai-benchmark/capacity_benchmark.py)
dengan 40 entri dan dua worker. Kolom HTTP memakai [http_admission_benchmark.py](../tests/ai-benchmark/http_admission_benchmark.py)
dengan 6.000 template sintetis, lima JPEG acak 640 × 360 dan cache hangat.
HTTP berhenti pada tahap tanpa wajah. Jangan membandingkan langsung kedua
harness. Pada pengujian HTTP, dua worker menghasilkan 30 balasan sibuk dan
tiga worker menghasilkan 21. Pertahankan dua worker untuk beban ringan
sambil menguji beban riil dengan wajah berizin. Saat image kandidat diuji
ulang dengan dua worker, 93 permintaan terukur selesai setelah retry,
28 balasan sibuk, dan dua galat uji yang disengaja terklasifikasi tepat
sebagai galeri tidak tersedia dan burst tidak valid.

## Verifikasi rilis 77e4ee82 pada 15 Desember 2026

Web Central berjalan di [layar presensi](https://absen.genfity.my.id/presensi).
Image AI memuat perubahan penghitung dan waktu per tahap. Kode API tetap
sama sehingga image API lama diberi tag rilis baru. Setelah upgrade,
empat container sehat, capture pilot aktif, aset publik cocok dengan build,
dan akses anonim ke kapabilitas petugas ditolak. Endpoint metrik internal
tidak tersedia lewat origin publik. Tidak ada migrasi database.

### Pengujian webcam laptop

YuNet dengan dua thread pada 640 × 480 menemukan satu wajah di 120/120
frame. Loop baca dan deteksi berjalan 10,1 FPS, waktu deteksi p50 48,36 ms
dan p95 54,96 ms. Pengukuran berikut mengirim lima JPEG per percobaan
melalui SSH ke fungsi inferensi privat menggunakan galeri sesi QA. Tidak
ada penulisan presensi. Kolom waktu mencakup pengambilan, deteksi lokal,
transfer dan respons AI. Format, kompresi dan kondisi berubah antarseri.

| Ukuran JPEG | Mutu JPEG | Durasi tiga percobaan (ms) | Hasil akhir |
| --- | ---: | --- | --- |
| 640 × 480 | 80 | 870, 758, 663 | 3 buram |
| 1280 × 720 | 90 | 1386, 1452, 1345 | 3 buram |
| 480 × 360 | 90 | 613, 492, 549 | 3 buram |

Pada konfigurasi tersinkron revisi 4, ambang ketajaman 45 menolak ketiga
burst tambahan 480 × 270 dalam proses terisolasi. Dengan input yang sama,
25 menolak ketiganya karena buram, 20 menghasilkan satu penolakan buram
dan dua liveness, 15 menghasilkan tiga penolakan liveness. Percobaan awal
yang hanya mengubah atribut pembungkus pencatat dikeluarkan dari hasil.
Ambang layanan tidak berubah. Hasil ini tidak mengukur akurasi pencocokan.

### Uji perangkat lunak dan pemulihan

- 581 tes Vitest, 9 skenario Chromium pada build produksi, 72 tes terarah
  AI/Edge, 44 tes API lokal dan 12 pengujian capture pada PostgreSQL 16
  terisolasi lulus. WebKit Windows tidak menyediakan API kamera pada
  pengujian ini. Uji pada HP fisik masih diperlukan.
- Playwright menyimulasikan respons POST hilang. Browser memeriksa hasil
  dengan GET memakai ID yang sama tanpa mengunggah ulang. Saat berhasil,
  kios menampilkan waktu sejak awal capture hingga respons konfirmasi.
  Metrik browser `presensi.capture-to-confirmation` mencakup jaringan dan
  penantian respons setelah transaksi. Pengukuran waktu commit persis
  memerlukan instrumentasi database tersendiri.
- Backup terenkripsi dipulihkan ke PostgreSQL 16 sementara tanpa jaringan.
  Revisi Alembic `b24d9e0f5123` dan jumlah baris sebelum sesi QA sesuai
  (4 siswa, 24 baris template termasuk riwayat, 6 sesi, 1 presensi, 3 event).
  Salinan uji dihapus. Penjadwalan backup masih nonaktif.

## Batas penerimaan

**MANUAL HARDWARE TEST REQUIRED** untuk membuktikan target median ≤3 detik
hingga commit, akurasi, liveness dan kapasitas pada kedua perangkat sasaran.
Gunakan [matriks laporan](capstone-report-sync.md) dan [protokol lapangan](pengujian.md).
Pisahkan peserta terdaftar, non-roster, wajah berdekatan, foto, koneksi
terputus, pengiriman ulang dan sesi ditutup saat proses berjalan. Catat
jumlah percobaan, salah identitas, penolakan, duplikasi, p50 dan p95 per
profil tanpa merekam foto, embedding atau kredensial. Uji pemulihan backup
sebelum penggunaan resmi.

## Uji kamera lintas perangkat, 15 Desember 2026

Backend pilot `ac675d1e` dan frontend `b60683ff`. Pada sesi QA, empat
dari lima kiriman pukul 15.35.08–15.36.03 WIB berakhir dengan
`frame_blurry`. Revisi 5 mengubah batas varians Laplacian Web Central
dari 45 ke 25 untuk uji terawasi. Ambang liveness 0,80, kemiripan 0,65,
margin 0,20 dan tiga bukti konsisten tetap berlaku. Pengaturan ini
berlaku untuk seluruh layanan Web Central sampai ada revisi pengganti.
Untuk mengembalikan nilai awal, publikasikan revisi baru dengan batas
ketajaman 45 setelah memeriksa pengaturan terkini.

Delapan percobaan pertama setelah perubahan menghasilkan dua penolakan
tanpa wajah, empat liveness, satu pencocokan dan satu keberhasilan.
Tidak ada penolakan akhir karena buram pada sampel ini. Kamera dan kondisi
dapat berbeda antarpercobaan. Angka ini tidak mengukur akurasi produksi.
Dua siswa yang berhasil masing-masing memiliki satu presensi dengan
event matched dan liveness lulus. Selisih waktu penerimaan Core hingga
recorded_at adalah 374 dan 366 ms. Waktu ini tidak mencakup pengambilan
gambar, unggahan atau pengiriman respons ke layar.

Uji sintetis membuktikan bahwa penolakan frame terakhir dapat membatalkan
konsensus sebelumnya. Versi diagnostik `99a42738` menambahkan penghitung
agregat privat `frame_counts` dan `lost_consensus_bursts`. Angka tersebut
tidak tersedia untuk percobaan sebelumnya. Hindari menyimpulkan penyebab
kelima frame hanya dari hasil akhir. Penghitung dimulai ulang ketika
pool AI diganti. Jangan mengubah threshold identitas berdasarkan satu
peserta atau memakai kecocokan lama sesudah penolakan.
