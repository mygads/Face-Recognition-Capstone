# AI Web Central

Panduan aktif untuk presensi melalui kamera browser HP/laptop. Core API,
PostgreSQL, dan AI Service berjalan di server; tidak diperlukan agent native
atau registrasi perangkat kamera. Pilih satu profil per instalasi.

## Mulai menggunakan aplikasi

| Kegiatan | Lokasi | Hasil |
| --- | --- | --- |
| Uji kamera lokal | /app/browser-camera-test | Tidak mengirim frame atau mencatat presensi |
| Preview kamera | /app/camera-preview | Landmark lokal; preview identitas untuk operator berwenang |
| Presensi | /presensi | PIN lab, sesi aktif, hasil presensi dari Core |
| Presensi oleh petugas | Detail sesi > Presensi kamera browser | Capture dengan izin operator |
| Konfigurasi | /app/ai-setup | Kesiapan model, konfigurasi dan status aktivasi |

### Kiosk

Buka sesi dari dashboard guru. Pada layar kiosk pilih laboratorium, masukkan
PIN, izinkan kamera, lalu posisikan satu peserta di depan kamera. PIN memberikan
grant capture khusus lab, bukan akses staf. Tanpa sesi aktif, kamera menunggu.
Refresh tab memulihkan grant yang belum kedaluwarsa. Ganti layar jika perlu
mengubah lab; rotasi PIN membatalkan grant lama.

Saat panduan muncul, kedipkan kedua mata perlahan dan buka kembali.
Tetap lihat layar seperti biasa. Jika verifikasi gagal, pastikan seluruh wajah
terlihat dan ikuti panduan kedip berikutnya. Petugas dapat mencatat presensi
secara manual bila peserta kesulitan berkedip atau panduan tidak tersedia.
Setelah presensi berhasil atau sudah tercatat, kosongkan area kamera untuk
peserta berikutnya. Catatan pertama tidak ditimpa. Jika hasil belum
terkonfirmasi, periksa catatan sesi sebelum mencoba ulang. Presensi manual
tetap tersedia.

### Preview identitas

Operator dengan izin pendaftaran wajah dapat mencentang **Peserta setuju dan saya mengawasi**
setelah memastikan peserta menyetujui pemeriksaan dan diawasi. Tidak
memerlukan sesi presensi aktif; hasil tidak mencatat kehadiran.
Hapus centang untuk mengakhiri pemeriksaan. Preview
anonim hanya memberikan panduan lokal, tanpa lookup identitas.

## Instalasi lokal

Prasyarat: Git, Python 3.11+, Node/npm sesuai
[package.json](../apps/web/package.json), Docker Compose v2. Pada Windows,
pilih AI Web Central di Presensi.cmd atau gunakan:

```powershell
py -3 scripts/start-local.py --profile web-central --compose-project presensi-local-dev
```

Pada Ubuntu, ganti peluncur dengan python3. Development hanya loopback.
Hentikan Vite lalu jalankan `scripts/dev.py dev-down --compose-project presensi-local-dev`
dengan peluncur Python yang sama. Jangan menghapus volume.

## Deployment Ubuntu

Ikuti [deployment umum](deployment.md) dan
[keamanan](security-and-privacy.md). Gunakan base compose.ai-edge.yml,
overlay compose.ai-web-central.yml, compose.web-frontend.yml,
opsional compose.cloudflare-origin.yml dan terakhir compose.resources-4c6g.yml.
Jangan gabungkan overlay STB. Rahasia dan kredensial di luar Git; gunakan
[contoh environment](../infra/deployment/ai-web-central.env.example).
Hanya origin web HTTPS yang dipublikasikan; database, AI dan endpoint internal
tetap privat. Browser membutuhkan HTTPS kecuali localhost.

### Persiapan pemeriksaan kedipan

Jalankan `npm run build` dari `apps/web`. Salin `public/models/face_landmarker.task`
dari hasil penyiapan model ke direktori bobot yang dipasang sebagai `/models`
di AI Service. Periksa SHA-256 sesuai [daftar model](models.md). Ulangi saat
memperbarui aset. Gunakan image AI yang menyertakan LiteRT. Konfigurasikan
`PRESENSI_WEB_BLINK_CLOSED_RATIO` dari pengukuran lokal (lebih dari 0 dan
kurang dari 1) dan gunakan sampling setiap satu gambar. Tanpa berkas atau
konfigurasi valid, pengenalan web tidak siap.

Untuk pilot ini rasio 0,50 dipakai sebagai nilai uji. Pada satu relawan,
bukaan mata relatif terhadap lebarnya sekitar 0,35 saat terbuka dan sempat
di bawah 0,10 saat berkedip. Periksa kembali pada kamera dan peserta lain.
Uji foto cetak, tampilan HP dan pemutaran video secara terpisah. Pemeriksaan
ini tidak menjamin penolakan video, kamera virtual atau kiriman yang direkayasa.
Pengawasan petugas tetap diperlukan.

Profil fokus desktop bersifat opsional. Atur `VITE_WEBCAM_FOCUS_LABEL`
sesuai nama persis kamera dan `VITE_WEBCAM_FOCUS_DISTANCE` sesuai hasil uji
sebelum membangun web. Nilai ini terlihat di browser. Profil uji meminta
800 × 600 dalam mode otomatis dan memakai fokus 300 hanya pada webcam
yang sesuai dengan rentang 0 sampai 1023 dan langkah 1. Pilihan Fokus
otomatis di pratinjau mengembalikan pengaturan ke kamera. Perangkat lain
mengikuti pengaturan browser. Jika kamera profil menghasilkan 800 × 600,
seluruh rangkaian gambar dikirim pada ukuran itu, termasuk saat mencoba
ulang. Untuk webcam yang sama, `VITE_WEBCAM_CONTRAST` dapat diisi saat
build setelah uji lokal. Jika kosong atau di luar rentang perangkat,
kontras tetap mengikuti kamera. Tampilan video dan titik wajah mengikuti arah cermin untuk kamera
depan. Gambar untuk pemeriksaan tetap mengikuti orientasi asli kamera.

### Batas resource pilot

| Layanan | CPU | RAM |
| --- | ---: | ---: |
| PostgreSQL | 0,50 | 1792 MiB |
| Core API | 0,75 | 1024 MiB |
| AI Service | 2,50 | 3072 MiB |
| Web | 0,25 | 256 MiB |
| Total | 4,00 | 6144 MiB |

AI menggunakan dua worker pada konfigurasi pilot, OpenCV/BLAS satu thread
dan ONNX Runtime satu intra-op thread per worker. Kapasitas kamera fisik
serentak belum dibuktikan.

### Instalasi baru dan upgrade

Installer [deploy-web-central-pilot.sh](../scripts/deploy-web-central-pilot.sh)
ditujukan untuk instalasi baru dengan approval false. Siapkan source rilis,
image Core/AI bertag revisi, model yang disetujui, serta build web
di releases/REVISION/apps/web/dist. Buat akun produksi melalui CLI
`presensi_api.auth.create_user` setelah migrasi dan seed role.

Upgrade tanpa perubahan schema menggunakan
[upgrade-web-central-pilot.sh](../scripts/upgrade-web-central-pilot.sh).
Pastikan tidak ada sesi terbuka, database sehat, revisi ditinjau, model dan
konfigurasi sesuai. Direktori aset statis harus dapat dibaca Nginx
(direktori 755, file 644); jangan mengubah permission rahasia.

```bash
bash releases/REVISION/scripts/upgrade-web-central-pilot.sh REVISION
```

Jalankan pada host pilot dengan struktur ~/presensi-web-central. Gunakan
production.env dan release-overrides.env bersama-sama untuk operasi Compose
berikutnya. Skrip tidak menjalankan migrasi atau menghapus volume; melakukan
rollback aplikasi jika pemeriksaan gagal. Perubahan schema memerlukan
maintenance window dan backup/restore yang tervalidasi.

### Aktivasi dan kesiapan

PRESENSI_WEB_CAPTURE_APPROVED adalah otorisasi persisten pada server, bukan
checkbox harian. Instalasi baru default false. Upgrade mempertahankan true
hanya jika image Core/AI, aset web, dan konfigurasi deployment identik;
tidak pernah mengubah false menjadi true sendiri. Perubahan artefak runtime
memerlukan review. Aktivasi pilot tidak membuktikan akurasi atau persetujuan
seluruh peserta; sekolah tetap mengelola otorisasi, consent dan fallback.
Liveness wajib, threshold similarity/margin terkalibrasi dan model siap
tetap diperlukan. Jangan menurunkan threshold berdasarkan tebakan.

## Aliran data dan batas

- Capture mengirim lima JPEG berbeda dalam framing biner, sisi panjang
  maksimum 960 px. Dua gambar pertama menangkap mata terbuka dan saat
  berkedip. Setelah mata kembali terbuka, browser memilih tiga gambar
  berikutnya dalam jendela sekitar 100 ms per gambar. Persentase menunjukkan
  pengambilan gambar saja. Sesudahnya browser menunggu keputusan server.
  Untuk wajah besar, browser mengecilkan seluruh gambar dengan sisi panjang
  hingga 640 px atau 512 px saat mengulang setelah buram pada sumber
  beresolusi lebih tinggi. Webcam 640 × 480 mempertahankan ukuran asli
  saat mengulang dan mencoba kualitas JPEG lebih tinggi. Wajah kecil
  mempertahankan lebih banyak resolusi. Video pratinjau tetap utuh.
- Wajah depan yang jelas lebih besar dan terpisah dari orang di belakang
  dapat dipindai. Untuk dua wajah yang memenuhi ukuran minimum, AI memakai
  rasio sisi pendek minimal 1,8 dan menolak tumpang tindih setengah area
  wajah kecil atau lebih. Jika ragu, bergantian. Pendaftaran tetap satu wajah.
  Landmark browser hanya panduan posisi, bukan keputusan AI.
- Core memvalidasi sesi, scope, lease dan revisi roster. Lease lima menit,
  renew setiap 30 detik; tab tersembunyi, stop atau perubahan sesi mencabut
  akses. Kiosk menggunakan grant khusus lab.
- Galeri sesi dibatasi 3.000 template dan minimal dua identitas terdaftar.
  AI Service memproses frame dalam RAM; template tidak diberikan ke browser.
- Worker pool terbatas, maksimum enam penunggu pada konfigurasi pilot,
  batas tunggu 250 ms. Saat server menyatakan sibuk, kiosk menunggu
  kedipan baru untuk mencoba ulang. Jika status penyimpanan belum pasti, klien memeriksa
  tanda terima dengan ID yang sama tanpa mengunggah ulang gambar.
- Setelah penolakan kualitas atau wajah belum terverifikasi, kiosk menunggu
  satu wajah stabil dan memulai pemindaian baru dengan ID baru. Jeda naik
  dari 0,85 hingga 6 detik untuk wajah yang terus terlihat. Setelah berhasil,
  kosongkan area kamera sebelum peserta berikutnya. Warna hijau hanya muncul
  setelah konfirmasi Core. Durasi di layar dihitung dari deteksi satu wajah
  pada percobaan tersebut sampai respons diterima, termasuk waktu jaringan.
- Preview petugas mengulang pemeriksaan setelah persetujuan selama kamera
  aktif. Preview publik tidak menampilkan identitas atau mencatat presensi.
- Core memeriksa kembali otorisasi dan roster sebelum commit idempoten.
  Receipt memenuhi kebijakan retensi yang berlaku.

## Kamera kedua dan pemilihan frame

Untuk siswa yang sudah terdaftar, petugas dapat memilih **Tambah acuan dari
kamera lain** di Pendaftaran Wajah. Gunakan kamera kedua, periksa nama dan
konfirmasi hasilnya. Maksimal dua batch aktif untuk model dan versi yang sama.
Saat menambah acuan, tatap lensa kamera kedua tanpa menoleh. Sedikitnya tiga
foto berbeda harus lolos kualitas dan cocok dengan acuan lama pada ambang
`PRESENSI_ENROLLMENT_DUPLICATE_WARNING_THRESHOLD`. Satu foto terpilih yang
tidak cocok dapat disisihkan. Jika dua atau lebih tidak cocok, ulangi.
Pemeriksaan konflik dengan siswa lain tetap mencakup foto yang disisihkan.
Jika terjadi konflik, pilihan foto berubah saat konfirmasi, atau kelompok
acuan lama berubah, proses ditolak. Acuan lama tetap
tersedia. Uji ambang ini dengan pasangan lintas kamera sebelum operasional.

Setiap akun mendapat kuota terpisah untuk membaca kelas dan acuan, mengubah
acuan, dan memeriksa identitas di pratinjau. Pratinjau mengikuti jeda dari
server (`X-Preview-Interval` dalam detik) dan menunggu `Retry-After` jika
kuota habis. Kamera tetap berjalan. Setelah jeda, foto baru diambil hanya
jika petugas masih menyetujui pemeriksaan dan wajah siap. Pratinjau tidak
mencatat presensi.

Pada pratinjau petugas di desktop, format Otomatis dapat mencoba 4:3 pada
kamera yang sama setelah dua hasil buram atau belum terverifikasi dalam
mode lebar. Ini memberi ruang tambahan untuk dagu pada sebagian webcam.
Format 4:3 meminta 640 × 480, sedangkan 16:9 meminta 1280 × 720. Hasil
akhir bergantung pada kemampuan kamera dan browser. Pilih format secara
manual jika diperlukan. Pindah format tidak mengubah ambang server.

Kiosk membandingkan detail wajah dan cahaya secara lokal untuk memilih
frame utuh dalam setiap jendela pengambilan, termasuk frame terakhir. Jika
browser dan jalur HTTP/2 atau HTTP/3 mendukung, pengiriman dimulai saat
frame pertama siap. Frame terakhir menunggu pemeriksaan posisi. Server
memproses paket lengkap. Jika transport streaming gagal dengan status
0, 411 atau 501 dan posisi masih memenuhi syarat, browser dapat mengirim
ulang paket lengkap satu kali dengan ID percobaan yang sama.

Ketajaman pada sisi pendek hingga 96 piksel di server adalah metrik
diagnostik. Ambang lapangan tetap berlaku pada resolusi asli potongan wajah.
Uji wajah asli dan serangan layar secara terpisah pada setiap jenis kamera.
Jangan menurunkan ambang liveness hanya agar satu wajah lolos.

## Troubleshooting dan monitoring

| Gejala | Tindakan |
| --- | --- |
| Kamera tidak aktif | Periksa HTTPS, izin browser, kamera lain yang memakai perangkat |
| Wajah terdeteksi, belum terverifikasi | Periksa kualitas posisi, pencahayaan dan diagnostik privat; coba kembali |
| AI sibuk | Tunggu dan ulangi sesuai tombol; periksa worker dan antrean |
| Sesi belum aktif | Periksa jadwal, status sesi, lab dan PIN |
| Status biometrik nonaktif | Periksa otorisasi server dan kesiapan konfigurasi; gunakan manual bila diperlukan |
| Hasil belum pasti | Periksa catatan sesi; jangan ulangi upload yang belum terkonfirmasi |

Jalankan `python3 scripts/monitor-web-central.py` dari checkout rilis yang
sesuai pada host berwenang. Endpoint metrik internal tidak boleh dipublikasikan.
Counter processed, busy, error dan rejection per tahap bersifat agregat;
latensi p50/p95 internal bukan waktu kamera sampai presensi. Jangan log
gambar, embedding, skor individu, token atau password.

Pada versi dengan metrik terperinci, periksa `error_counts` untuk
memisahkan galeri yang belum dimuat dari timeout, versi model dan burst
tidak valid. `quality_counts` merangkum alasan akhir penolakan kualitas
per burst, termasuk wajah tidak terlihat, lebih dari satu wajah, ukuran,
ketajaman dan cahaya. Nilai null berarti layanan lama belum mengirim data.
Durasi `detect`, `liveness`, `embed` dan `match` dijumlahkan per burst
untuk tahap yang dijalankan. Sampel tidak ada bila proses berhenti lebih awal.
Lihat [hasil uji home server](audit-capstone.md).

## Pengujian dan pemeliharaan

Gunakan fixture sintetis untuk CI. Penerimaan lapangan memerlukan uji fisik
berizin, wajah terdaftar/tidak terdaftar, duplikasi, liveness, kondisi cahaya,
pemutusan jaringan, penutupan sesi, dan load serentak. Load test pilot telah
dicoba oleh pemilik; hasil terperinci belum tercatat di repository. Akurasi dan liveness lapangan ditangani pemilik proyek.
Backup pilot kosong tidak berlaku untuk database berisi peserta dan jadwalnya
sudah dinonaktifkan pada instalasi pilot saat ini. Lihat
[status operasional](operations-status.md), [pengujian](pengujian.md),
[model](models.md), dan [riwayat teknis](archive/ai-web-central-history-20261205.md).
Riwayat tersebut bukan panduan konfigurasi saat ini.
