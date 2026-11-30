# Gerbang rilis AI Edge

**Status:** kandidat untuk uji terisolasi. Lulus uji software bukan izin
mengaktifkan presensi wajah di lab. Gunakan fallback manual sampai tingkat
akurasi, keaslian wajah, kecepatan antrean, dan pemulihan Windows terverifikasi.

## Yang diperiksa pada putaran ini

| Skenario | Bukti uji software | Yang tidak dibuktikan |
|---|---|---|
| Putus/sambung atau jeda saat inferensi | `EdgeService.run()` dengan frame bernomor dan jadwal thread terkendali. Dua frame sebelum putus tidak diperhitungkan lagi; hasil inferensi dari generasi kamera lama tidak masuk antrean. | Waktu buka ulang kamera USB, operasi driver yang macet, sleep atau reboot fisik. |
| Pengiriman tertunda | SQLite antrean + Core tiruan: hasil dari sesi yang ditutup/diganti atau lease habis tidak mengganti feedback sesi aktif. Batch masih dikirim/dicatat dengan UUID asal. Respons Core cepat tidak tertimpa indikator menunggu. | Injeksi gangguan jaringan di PC lab atau penilaian data siswa. |
| Konfirmasi pengiriman tidak valid | Respons HTTP sukses tanpa keputusan Core yang cocok tidak menghapus UUID. Satu retry terjadwal dengan payload sama; konfirmasi tidak valid dua kali berturut-turut masuk dead-letter agar antrean berikutnya dapat diproses. | Pemulihan konfigurasi proxy serta rekonsiliasi dead-letter terhadap Core produksi. Dead-letter berarti hasil belum dapat dikonfirmasi, bukan bukti tidak tercatat. |
| Hint kiosk | HTTP loopback dan Chromium: hanya kotak kasar, bukan landmark atau identitas. Sinyal menunggu bersifat generik; hasil akhir tetap dari Core. Update nonkamera tidak menyegarkan deteksi wajah lama. | Kamera fisik dan pengukuran beban Windows. |
| Pergantian server | CLI setup pada file/SQLite sintetis: UUID dan profil sama **tidak** cukup bila origin berbeda atau asal lama tidak diketahui. Setup menolak sebelum mengubah config, token atau antrean. Ejaan host dan port bawaan yang setara tetap mempertahankan antrean. | Pemindahan database di balik hostname yang sama, atau pemulihan setelah listrik putus. |
| Pembatalan cek status pendaftaran | Browser dan unit: petugas bisa kembali saat bacaan status masih menggantung. Browser membatalkan baca tersebut; respons terlambat diabaikan; tidak ada upload atau kamera tambahan. | Pembatalan ini tidak menarik kembali sebuah konfirmasi simpan yang sudah dikirim. |

## Bukti historis interoperabilitas Windows

- Paket Python native Windows lama/baru diuji dengan Core dan PostgreSQL
  uji. Setelah Core mencatat satu event sintetis, proses pengirim dihentikan
  sebelum ack SQLite. Aktivasi kandidat ditolak ketika Core mati. Setelah Core
  hidup di origin yang sama, UUID yang sama dikirim ulang, SQLite menerima
  ack, dan rollback tidak menghidupkan antrean lama. PostgreSQL memiliki tepat
  satu event dan satu presensi terkait. Ini bukan reboot Windows atau tes
  kamera lab. Bukti historis ini tidak memverifikasi commit kandidat saat ini.

## Pemeriksaan software dan gerbang yang tersisa

- Di kiosk, konfirmasi tidak lagi menutup panduan antrean sampai presensi
  berikutnya. Hasil lama tetap terhitung tetapi tidak menampilkan nama. Uji
  Chromium menggunakan data sintetis dan tidak membuka kamera fisik.
- Belum lulus produksi: pasang/reboot di PC lab dengan akun terbatas,
  UVC/cahaya/antrian nyata, liveness, dan kalibrasi threshold lokal. Default
  Top1 dan margin tetap belum diisi, dan fallback manual tetap tersedia.

### Pengukuran 1:N siap diuji lokal, belum dikalibrasi

Alat [roster benchmark](../tests/ai-benchmark/README.md#offline-1n-roster-evaluation-ai-edge)
mengukur salah menerima peserta luar roster, gagal mengenali peserta roster,
dan memilih siswa yang salah. Galeri dan probe dipisah; salinan file identik,
identitas unknown yang ada di roster, dan galeri kurang dari dua identitas
ditolak. Percobaan yang gagal dibaca dilaporkan terpisah. Ini alat diagnostik,
bukan keputusan presensi dan bukan validasi ambang aktual.

### Pemilihan model dan ukuran keberhasilan

- Pertahankan YuNet + SFace saat ini. Benchmark upstream OpenCV tidak
  mengukur alur kamera sampai presensi pada PC sekolah. Evaluasi varian
  inti/kuantisasi hanya sebagai challenger: gunakan masukan holdout yang sama,
  sesuaikan ambang per varian, bandingkan latensi p95, FPIR/FNIR, penolakan
  kamera, dan hasil ganda. Jangan campur embedding dari model berbeda tanpa
  pengujian kompatibilitas atau rencana pendaftaran ulang.
- Untuk pilot berizin, ukur 1:N dengan probe peserta roster dan bukan roster
  secara terpisah, serta labeli kondisi terang, rendah, backlight, jarak,
  pose, oklusi, dan beberapa wajah. Laporkan pembilang/penyebut, ukuran
  galeri, serta ketidakpastian; angka agregat dari dataset penelitian bukan
  prediksi akurasi dalam lab.
- Catat p95 untuk frame segar, durasi pendaftaran (tinjau vs simpan),
  deteksi/pencocokan, Core commit, dan tampil di kiosk. Jangan melemahkan
  penolakan ambigu untuk mengejar target waktu. Uji tombol fallback manual
  saat kamera atau koneksi bermasalah; otomatis hanya setelah sign-off.

Rujukan: [NIST FRTE 1:N](https://pages.nist.gov/frvt/html/frvt1N.html),
[OpenCV Zoo SFace](https://github.com/opencv/opencv_zoo/tree/main/models/face_recognition_sface),
[CLIB-FIQA, CVPR 2024](https://openaccess.thecvf.com/content/CVPR2024/papers/Ou_CLIB-FIQA_Face_Image_Quality_Assessment_with_Confidence_Calibration_CVPR_2024_paper.pdf),
dan [W3C ARIA22](https://www.w3.org/WAI/WCAG22/Techniques/aria/ARIA22).

## Urutan sign-off di PC Windows lab terisolasi

1. **Identitas rilis.** Pakai commit yang dipatok dan checkout bersih. Jalankan [preflight Windows](windows-lab-pilot.md), lalu buktikan login dan baca data dari database yang tepat. HTTP 200 pada health endpoint saja bukan bukti DB, migrasi, pairing atau kredensial yang benar.
2. **Rollback yang dapat dipulihkan.** Pakai PC/VM lab uji dan database yang berbeda dari produksi. Dengan satu event sintetis masih mengantre, uji pasang, ulang pasang, upgrade gagal, jeda di tengah aktivasi, reboot, dan rollback. Pastikan versi, config, token, serta folder antrean menunjuk ke server yang benar, dan server mencatat event tepat satu kali. Helper sekarang menandai aktivasi config/token, memblokir startup agent selama marker ada, dan bisa memulihkan pasangan lama setelah proses mati atau mempertahankan pasangan baru yang sudah lengkap. Launcher pilot dapat memilih slot program/venv terpisah dengan preflight dan rollback pointer; proses runtime menahan lock config sendiri walau launcher mati. Kompatibilitas antrean sintetis antarkedua versi telah diuji di Windows. Instalasi paket sekolah dan ketahanan terhadap putus daya/reboot masih perlu diverifikasi.
3. **Restore sungguhan.** Pulihkan backup database dan keyring yang sesuai ke DB/volume terpisah. Pastikan data kontrol tidak tertimpa, akun/role dan data sintetis bisa dibaca, UUID tidak duplikat, waktu pemulihan tercatat, lalu bersihkan hanya artefak uji yang sudah disepakati.
4. **Gangguan perangkat.** Dengan akun terbatas, uji satu pemilik kamera, cabut/pasang, pause/resume, browser reload, jaringan putus, listrik/reboot dan penggantian operator. Saat perangkat stale/putus, video/kotak lama tidak boleh tampak segar; manual tetap tersedia. Pantau jumlah antrean dan periksa umur event sintetis secara terpisah karena dashboard belum melaporkan umur event paling tua.
5. **Kalibrasi dan antrean.** Gunakan peserta yang berizin dan kondisi representatif. Pecah ukur waktu baca kamera, inferensi, commit Core, dan tampil di kiosk. Tolak otomatisasi bila ada salah identitas, sukses palsu atau ganda. Catat perangkat, model, commit, skenario, jumlah sampel, hasil manual, anomali, operator dan penanggung jawab sign-off. Detail ada di [audit antrean AI Edge](ai-edge-queue-audit.md).

Tidak ada perubahan ambang, masa toleransi terlambat, model, atau deployment
dalam audit ini. AI Central bukan bagian dari sign-off lapangan ini.
