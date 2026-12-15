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

## Batas penerimaan

**MANUAL HARDWARE TEST REQUIRED** untuk membuktikan target median ≤3 detik
hingga commit, akurasi, liveness dan kapasitas pada kedua perangkat sasaran.
Gunakan [matriks laporan](capstone-report-sync.md) dan [protokol lapangan](pengujian.md).
Pisahkan peserta terdaftar, non-roster, wajah berdekatan, foto, koneksi
terputus, pengiriman ulang dan sesi ditutup saat proses berjalan. Catat
jumlah percobaan, salah identitas, penolakan, duplikasi, p50 dan p95 per
profil tanpa merekam foto, embedding atau kredensial. Uji pemulihan backup
sebelum penggunaan resmi.
