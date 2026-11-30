# Audit AI Edge: pendaftaran, preview, dan antrean

**Keputusan pilot:** satu orang di zona pengambilan; kamera RGB 640×480 dengan target 30 FPS; YuNet cap 640 px. Pisahkan antrean dari bidang pandang kamera. Jika sistem tidak yakin atau belum terverifikasi, gunakan presensi manual. Ini titik awal untuk diuji, bukan konfigurasi universal atau tanda siap produksi.

## Perbaikan dalam salinan review

| Masalah | Perbaikan dan batas |
|---|---|
| Dua wajah yang bertumpuk bisa dianggap satu target dengan wajah latar | Tumpang tindih substansial pada kotak yang terdeteksi memicu coba ulang sebelum embedding. Tidak membantu jika detektor hanya melihat satu dari dua orang. |
| Target berganti walau kotak berikutnya tidak lagi bersinggungan | Bukti temporal direset ketika kotak target putus. Fallback berlaku jika kontinuitas ambigu. Tidak membuktikan identitas saat dua orang berganti di lokasi sama di antara frame tersampel. |
| Driver bisa mengulang JPEG meski nomor frame naik | API hanya memproses setiap byte-frame yang unik. Kurang dari tiga berbeda ditolak sebelum inferensi. Frame duplikat tidak menambah template. Bukti review tetap mengikat upload asli. Byte berbeda bukan verifikasi bahwa pose berbeda atau orangnya sama; petugas perlu memeriksa identitas sepanjang pendaftaran. |
| Error capture mudah luput di atas roster | Pesan tepat di kartu capture, fokus keyboard, nomor foto yang gagal, dan langkah retake. Review gagal tidak menyimpan acuan. Empat foto terpandu tetap dipakai dan kriteria kualitas tidak dilonggarkan. |
| Overlay wajah baru bisa diberi label dari hasil lama; kiosk menggambar beberapa outline | Overlay staff netral, hasil presensi terakhir terpisah. Kiosk tidak menjalankan model browser. Sinyal agent memberi panduan dan satu kotak kasar; kotak disembunyikan jika lebih dari satu wajah. Mesh padat hanya di alur petugas. |

Kasus penggunaan yang diaudit adalah AI Edge. Aturan geometri berada di
recognition-core bersama dan bisa dipakai profil lain; belum ada pilot fisik
AI Central. Tidak ada konfigurasi perangkat, ambang, atau deployment yang diubah.

Pada pendaftaran: pilih siswa, cocokkan data, pastikan satu orang dalam bingkai, lalu pandu empat foto (lurus, sedikit kiri, sedikit kanan, lurus). Minimal tiga harus berbeda dan lolos kualitas. Review tidak mengaktifkan acuan. Konfirmasi terpisah yang menyimpan; jika respons confirm putus, coba bukti dan frame yang sama atau cek roster bila bukti habis. Jangan mengurangi pemeriksaan kualitas untuk mengejar kecepatan.

## Iterasi lanjutan: pemulihan garis bantu di browser

- Worker MediaPipe hanya menyajikan garis bantu. Jika memuat lebih dari 30 detik, satu frame menggantung lebih dari 2 detik, atau GPU/browser melaporkan error, worker dihentikan dan garis, ukuran frame diagnostik, serta FPS lama dibersihkan. Video dan hasil presensi dari agent/server tidak diubah.
- Tab tersembunyi tidak memulai worker. Saat tab disembunyikan, pekerjaan lama dibatalkan dan hasilnya diabaikan; tab yang dibuka kembali memulai instance baru. Snapshot asinkron yang terlambat ditutup tanpa mengganggu worker pengganti.
- Jalur normal tetap mencoba GPU lalu CPU jika inisialisasi GPU gagal. Di halaman **Preview Kamera Presensi**, petugas bisa memilih **Coba ulang garis bantu** untuk mencoba CPU tanpa menyambungkan ulang video. Tidak ada retry berulang di latar belakang.
- Hanya satu frame dikirim per giliran. Saat menunggu hasil tidak ada timer polling tambahan; target tetap maksimum 15 sampel/detik. Ini mengurangi pekerjaan penjadwalan yang mubazir, bukan hasil ukur FPS PC lab.
- Verifikasi: tujuh skenario unit lifecycle, serta uji Chromium yang memaksa startup worker gagal lalu membuktikan tombol retry tidak mengganti URL stream dan status pengenalan agent tetap tampil. Uji build dengan frame kosong buatan tidak mewakili akurasi atau pencahayaan di lab.

## Iterasi performa dan pemulihan pendaftaran

| Kandidat | Bukti | Keputusan |
|---|---|---|
| Lepas model browser kedua di kiosk publik | Chromium memakai fixture sesi aktif yang sama. Sebelum: 1 worker dan 5 permintaan yang cocok dengan model/WASM; sesudah: 0 worker dan 0 permintaan tersebut. Uji 1→2 wajah masih menampilkan pesan bergantian dan menyembunyikan kotak. | Pakai sinyal agent untuk kotak kasar yang segar. Sebelum sesi, tampilkan “Menunggu sesi”, bukan hasil deteksi; bila sinyal hilang, jangan klaim tidak ada wajah. Mesh padat tetap tersedia di halaman petugas. |
| Buang frame kedaluwarsa sebelum resize/JPEG | 300 frame per varian, OpenCV/Linux, frame sintetis dengan 20% sengaja basi: 300→240 encode. Pada semua frame segar tetap 300→300; JPEG dan nomor urut identik. | Terapkan. Pemeriksaan kedua setelah encode tetap wajib untuk menangkap pause/clear bersamaan. Angka campuran ini bukan persentase frame basi yang biasa terjadi di lab. |
| Urutkan ID yang seri sebagai angka UUID | Pada 120 acuan sintetis, matcher p50 0,578→0,520 ms dan p95 0,788→0,716 ms (600 per varian). Urutan, skor, dan keputusan identik di uji pembanding. p95 pengenalan penuh dengan model/kamera tiruan tidak konsisten membaik. | Terapkan pengurangan kecil tanpa cache acuan, dependensi baru, atau perubahan ambang. Tidak perlu Faiss/HNSW untuk membuktikan kandidat ini. |
| Periksa hasil konfirmasi pendaftaran yang belum pasti tanpa reload | Browser dan unit membuktikan petugas tetap pada siswa/kelas asal dan hanya membaca status; tidak upload ulang atau membuka kamera. Status “belum terlihat” tidak disamakan dengan “simpan pasti gagal”. | Terapkan. |

Pola drop visual dibandingkan dengan [kode FlowLimiter MediaPipe v0.10.32](https://github.com/google-ai-edge/mediapipe/blob/v0.10.32/mediapipe/calculators/core/flow_limiter_calculator.cc#L104-L146), [paper MediaPipe](https://arxiv.org/abs/1906.08172), dan [antrean OpenCV MSMF 4.12.0](https://github.com/opencv/opencv/blob/4.12.0/modules/videoio/src/cap_msmf.cpp#L437-L453). Pola itu **tidak** berlaku untuk pengiriman presensi atau jepretan pendaftaran. [Implementasi Chromium rVFC](https://chromium.googlesource.com/chromium/src/+/5f0a846a46897e5bb123c7be9baeaef20cf6343d/third_party/blink/renderer/modules/video_rvfc/video_frame_callback_requester_impl.cc) relevan hanya bagi elemen video, bukan MJPEG berbasis gambar. [Paper Faiss](https://arxiv.org/abs/2401.08281) dan [implementasi pencarian exact](https://github.com/facebookresearch/faiss/blob/main/faiss/IndexFlat.cpp) menjadi pembanding, bukan dependensi yang ditambahkan. Benchmark belum mengukur konsumsi CPU browser Windows, FPS fisik atau akurasi lapangan.

## Ukuran dan confidence detektor yang diuji

PC-MYoga, OpenCV CPU, YuNet sesuai checksum repo. Tujuh tipe komposisi sintetis × 10 frame per opsi. Potret dari [ControlFace10K](https://huggingface.co/datasets/HuMInGameLab/ControlFace10K) (CC BY 4.0), varian 512 px dari [mirror](https://huggingface.co/datasets/TajwarC/ControlFace10k-restructure). Identitas dipakai ulang antar-komposisi. Box label berdasar komposisi sintetis. Tidak ada foto/embedding disimpan, kamera tidak dinyalakan. Latensi adalah **resize + deteksi saja**, tidak termasuk SFace, delay antarsampel, server, atau kiosk.

| Lebar / confidence | p95 deteksi | Satu wajah normal terdeteksi | Dua jelas ditandai ambigu | Dua wajah dalam simulasi blur ditandai ambigu | Occlusion ditandai ambigu | Wajah kecil terdeteksi |
|---|---:|---:|---:|---:|---:|---:|
| 320 / 0,90 | 8,8 ms | 9/10 | 9/10 | 9/10 | 0/10 | 23/40 |
| 480 / 0,90 | 18,2 ms | 9/10 | 9/10 | 6/10 | 0/10 | 32/40 |
| **640 / 0,90** | **33,9 ms** | **10/10** | **10/10** | **10/10** | **0/10** | **36/40** |
| 640 / 0,85 (eksperimen) | 40,7 ms | 10/10 | 10/10 | 10/10 | 4/10 | 40/40 |

Di 640/0,90, semua 10 frame tertutup sebagian hanya menghasilkan satu deteksi dan wajah itu bisa lolos kualitas awal. **Itu bukan hasil presensi.** Pengaman overlap hanya bekerja pada kotak yang ada. Opsi 0,85 membantu 4/10, tetapi belum membenarkan perubahan default. Opsi 320/480 lebih cepat di CPU, tetapi lebih sering salah mengartikan kasus ramai. Angka kamera sebelumnya di PC yang sama: 640×480 sekitar 29,9 FPS, 720p hanya 9,8 FPS, dan estimasi deteksi+align+embedding p95 96,1 ms untuk satu peserta. Itu bukan pengukuran antrean.

Benchmark terpisah pada matcher Edge yang benar-benar dipakai, 180 permintaan
per ukuran galeri, vektor acak 128 dimensi (bukan citra atau identitas):

| Roster × acuan per orang | p95 matcher |
|---|---:|
| 20 × 3 | 1,501 ms |
| 40 × 3 | 2,647 ms |
| 60 × 3 | 3,988 ms |
| 60 × 5 | 6,261 ms |
| 120 × 5 | 16,492 ms |

Ini hanya pembandingan vektor dan pengurutan kandidat. Untuk kelas biasa, jangan
kurangi acuan yang sah demi angka ini. Prioritaskan pemilihan zona/kamera dan
profil preview; optimasi matriks galeri per sesi baru layak bila profiling
lapangan menunjukkannya dominan. Cache semacam itu harus bisa dihapus saat
sesi, model, acuan aktif, atau kebijakan berubah.

## Setting awal dan alternatif yang perlu dibuktikan

- **Kamera:** DirectShow RGB 640×480 target 30 FPS sebagai opsi awal Windows. Ukur mode yang benar-benar dipilih driver, fokus, tinggi/sudut, ukuran wajah dan cahaya dari depan. Hindari cahaya kuat di belakang. Coba 720p jika manfaat kualitas dan cadence nyata terbukti di PC lab.
- **Detektor:** cap 640, confidence 0,90, NMS 0,30. Jangan samakan confidence YuNet dengan ambang kemiripan SFace. Pertahankan 80 px minimum, batas ketajaman 45, terang 25–235 sebagai baseline pengujian, bukan target universal. Catat nilai yang benar-benar diterapkan perangkat, bukan hanya file contoh.
- **Konsensus:** baseline contoh tiga frame setuju, stride 6, TTL 3 detik, best 5/history 10. Pada 29,9 FPS, dari sampel pertama ke ketiga minimal ideal sekitar 0,40 s; belum termasuk fase sampling, frame ditolak, inferensi dan I/O. Jangan turunkan jumlah frame atau ambang untuk mengejar kecepatan.
- **Landmark:** 478 titik MediaPipe adalah bantuan visual, bukan identitas, liveness, atau bukti hadir. Worker di halaman petugas saat ini maksimum 15 sampel/detik, maksimal tiga wajah, input sekitar 130 ribu piksel, GPU dengan fallback CPU. Kiosk publik memakai video + panduan agent. Ukur CPU dan umur frame di Windows lab; jangan ubah pengaturan detektor untuk mengejar performa UI. Hanya agent membuka webcam.
- **Model:** pertahankan YuNet + SFace untuk pilot terkontrol. SCRFD bisa jadi kandidat detektor A/B setelah aset/lisensi diverifikasi; belum dicoba, bukan pengganti default. Mengganti recognizer perlu uji identitas dan kesesuaian template. Perizinan dan asal model/data dinilai terpisah sebelum pemakaian sekolah.
- **Aktivasi:** Top-1 dan margin tetap null sampai kalibrasi lokal. Jangan impor ambang contoh OpenCV untuk verifikasi 1:1 ke presensi 1:N. Liveness/anti-penyamaran harus diuji terpisah; tanpa syarat itu, pakai presensi manual.

## Rencana uji antrean dan produksi

1. Tandai satu zona berdiri; antrean dan pendamping di luar bidang pandang. Untuk throughput lebih tinggi, pertimbangkan dua jalur fisik terpisah setelah menguji deduplikasi lintas perangkat. Simulasi perencanaan: 3 s/orang berarti 20 orang/menit/lajur ideal tanpa retake, bukan hasil lab.
2. Uji 1/2/4 orang di/sekitar zona, roster 20/40/60, pengguna tak terdaftar, perbedaan tinggi, warna kulit dan kacamata, cahaya nyata terang/redup/backlight, wajah saling menutup, orang bersilangan, frame berhenti, kamera/jaringan putus lalu kembali. Untuk awal, gunakan relawan dewasa yang menyetujui; data siswa nyata hanya lewat prosedur sekolah yang sah, tidak lewat CI/cloud.
3. Pisahkan FPS baca nyata, frame terjatuh, p50/p95 tiap tahap, p95 dari wajah siap sampai catatan server terlihat di kiosk, orang/menit, panjang antrean, retry, timeout. Uji tanpa viewer, kiosk saja, dan kiosk+preview pada PC yang sama. Target pilot, belum tercapai terukur: frame segar pertama ≤2 s p95, pendaftaran dua tahap ≤12 s p95 (ukur jeda operator terpisah), presensi terlihat di kiosk ≤3 s p95 dari wajah siap.
4. Laporkan FPIR (orang tak terdaftar keliru diterima), FNIR (orang sah tidak benar dikenali), salah identitas di roster, hasil manual, serta denominator per skenario. Pisahkan orang/sesi untuk kalibrasi dan holdout. Jangan jadikan frame berulang sebagai jumlah peserta. Satu salah catat/ganda menghentikan pilot otomatis untuk ditinjau. Nol salah cocok dalam sampel kecil bukan jaminan.

## Rujukan primer

- [YuNet](https://link.springer.com/article/10.1007/s11633-023-1423-y) dan [WIDER FACE](https://arxiv.org/abs/1511.06523): skala, pose dan occlusion; benchmark paper bukan kinerja PC lab.
- [SFace](https://arxiv.org/abs/2205.12010) dan [tutorial OpenCV DNN](https://legacy-docs.opencv.org/4.x/d0/dd4/tutorial_dnn_face.html): model dan contoh verifikasi 1:1, bukan threshold presensi 1:N.
- [NIST FRTE 1:N](https://pages.nist.gov/frvt/html/frvt1N.html), [NIST FIVE video](https://www.nist.gov/publications/face-video-evaluation-five-face-recognition-non-cooperative-subjects) dan [NIST FATE PAD](https://pages.nist.gov/frvt/html/frvt_pad.html): pisahkan uji identifikasi, kualitas video, dan anti-penyamaran.
- [Google MediaPipe Face Landmarker](https://developers.google.com/edge/mediapipe/solutions/vision/face_landmarker?tab=Web): deteksi sinkron pada web, worker, smoothing satu wajah; mesh bukan bukti hadir.
- [SCRFD, ICLR 2022](https://openreview.net/pdf/d7b9dd38011f418b1c66bb378aef38a25d8c9bf5.pdf): alternatif detektor untuk eksperimen terkontrol, belum diukur di host ini.
