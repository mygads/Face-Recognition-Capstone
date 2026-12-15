# Panduan cepat operator Windows untuk AI Edge dan AI Web Central

Panduan ini untuk **uji/development pada satu PC Windows**, dengan alamat
loopback. Bukan pengganti [runbook produksi sekolah](deployment.md) atau
[panduan PC kamera lab dengan Core sekolah terpisah](windows-lab-pilot.md).
Jangan memakai data biometrik siswa nyata untuk UAT.

## 1. Persiapan sekali

- Windows 10/11 64-bit, akun Windows yang sama setiap hari, Git, Python 3.11+
  dengan perintah `py -3`, Node.js dan npm sesuai `apps/web/package.json`.
- Untuk Docker: instal Docker Desktop + WSL2/Linux containers dan selesaikan
  setup awal Docker Desktop. Launcher akan membuka Docker bila belum aktif.
- Untuk native: PostgreSQL 16 tidak perlu dipasang manual. Launcher memakai
  PostgreSQL 16 resmi yang sudah tersedia atau mengunduh ZIP vendor yang
  dipin SHA-256 ke data privat checkout. Tidak membuat Windows Service.
  Alternatif offline: `py -3 scripts/windows-native-edge.py setup --auto-postgres --pg-archive "D:\postgresql-16.16-2-windows-x64-binaries.zip"`.
- Siapkan koneksi internet untuk Python/npm, model dan Docker image. Model
  YuNet/SFace untuk evaluasi memerlukan persetujuan lisensi dan kalibrasi
  sebelum penggunaan operasional. Web/API bisa diperiksa tanpa kamera.

Clone checkout baru bila memilih mode baru; database Docker/native berbeda
dan tidak otomatis dipindahkan. Jangan hapus volume atau state untuk ganti mode.

```powershell
git clone --branch main https://github.com/mygads/Face-Recognition-Capstone.git
cd Face-Recognition-Capstone
```

Klik **Presensi.cmd**, pilih AI Edge lalu mode native/Docker, atau pilih salah satu profil central. Untuk Edge, pilih menu **1. Setup pertama dan nyalakan**. Panduan Edge berikut tetap berlaku.
Alternatif: klik dua kali `Setup-Presensi-Tanpa-Docker.cmd` atau
`Setup-Presensi-Docker.cmd`. Setup menginstal dependensi, memigrasikan database
dan membuat akun admin hanya pada DB kosong; kemudian launcher menyalakan
stack. Jika ada kegagalan, baca pesan, perbaiki penyebab, ulangi setup.
Jangan membuat ulang data untuk memperbaiki port yang terpakai.

| Mode | Web default | Core default | PostgreSQL default |
| --- | --- | --- | --- |
| Native | http://127.0.0.1:15173 | http://127.0.0.1:18000 | 55432 |
| Docker | http://127.0.0.1:5173 | http://127.0.0.1:8000 | 5432 |

Port native dapat dipilih saat setup pertama dengan opsi `--pg-port`,
`--api-port`, `--web-port`. Port Docker berasal dari `.env` (`POSTGRES_PORT`,
`API_PORT`, `WEB_PORT`); siapkan sebelum setup pertama. Jika port ditolak Windows,
pilih port bebas, bukan mematikan layanan lain. Gunakan checkout baru jika
pengaturan yang sudah disimpan berbeda. Semua tetap terikat ke 127.0.0.1.

## 2. Login pertama

Email admin development: `admin@local.test`. Ambil password sementara di
terminal privat tanpa rekaman. Native: lokasi `settings.json` dicetak setup
(lihat [panduan native](windows-native-edge.md#login-pertama)). Docker:
baca hanya `PRESENSI_BOOTSTRAP_PASSWORD` di `.env`, seperti
[panduan akun awal](../README.md#akun-awal-dan-penggantian-kata-sandi).
Jangan kirim password atau bundle ke chat, log, Git, atau screenshot.
Ganti password saat diminta. Setup berulang tidak mereset admin yang sudah ada.

## 3. Penggunaan harian

| Operasi | Native | Docker terkelola |
| --- | --- | --- |
| Nyalakan | Mulai-Presensi-Tanpa-Docker.cmd | Mulai-Presensi-Docker.cmd |
| Matikan | Matikan-Presensi-Tanpa-Docker.cmd | Matikan-Presensi-Docker.cmd |
| Cek status | Cek-Presensi-Tanpa-Docker.cmd | Cek-Presensi-Docker.cmd |

Untuk restart, gunakan menu 13 atau matikan, pastikan runtime berhenti,
lalu nyalakan kembali.
Launcher hanya menghentikan proses/project miliknya dan **tidak menghapus
volume atau database**. Biarkan terminal start tetap terbuka. Start harian
tidak mengulang instalasi, migrasi, atau bootstrap. Setup/upgrade eksplisit
dilakukan setelah runtime berhenti dan backup sesuai kebijakan.

Docker terkelola memakai project tetap per checkout, berbeda dari launcher
lama `Mulai-Presensi-Lokal.cmd`. Jika checkout sudah mempunyai project lama,
gunakan launcher asal atau checkout terpisah; jangan menimpa volume.

## 4. Kamera dan perangkat

### Pairing pertama

1. Pilih mode yang sama seperti setup. Jalankan menu 5 agar Core/web hidup
   tanpa agent kamera. Biarkan terminal itu terbuka.
2. Login admin, buat laboratorium dan perangkat AI Edge uji, unduh bundle
   perangkat dari dashboard. Gunakan URL Core pada tabel bagian 1, bukan URL
   web atau URL server sekolah.
3. Buka Presensi.cmd di jendela lain, pilih mode yang sama dan menu 6. Masukkan
   path file bundle. Setelah berhasil, hentikan stack dengan menu 3.
4. Native: untuk memilih kamera ketika stack berhenti, jalankan
   `py -3 scripts/windows-native-edge.py camera-configure`.
   Docker: ikuti wizard pemilihan kamera pada installer; gunakan perintah
   configure-camera yang dicetak installer bila perlu mengubah pilihan.
5. Nyalakan kembali dengan menu 2, cek menu 4, pastikan perangkat Online dan
   preview bergerak. Hapus bundle unduhan yang mengandung rahasia setelah
   verifikasi. Jangan menganggap preview/heartbeat sebagai bukti kalibrasi.

### Penggantian perangkat dan antrean

**Webcam saja berubah?** Jangan hapus device dan jangan reset antrean.
Hentikan agent dan konfigurasi ulang indeks/resolusi/FPS dengan identitas
yang sama.

**Device lama dinonaktifkan/dicabut dan ingin mendaftarkan device baru?**
Gunakan alur berikut, bukan memaksa pairing biasa:

1. Akhiri sesi aktif. Bila antrean lama masih harus dikirim, sinkronkan
   melalui device lama sebelum kredensial dicabut. Cek pending/dead-letter
   pada panel perangkat. Dead-letter tidak otomatis dikirim ulang.
2. Hentikan stack (menu 3 atau menu 10 bila memakai autostart). Pastikan
   agent berhenti dan tidak ada tugas/jadwal lain yang memulainya lagi.
   Jika antrean masih dibuka proses lain, tutup proses tersebut secara normal.
3. Nyalakan Core/web melalui menu 5. Cabut perangkat lama di dashboard jika
   belum dicabut, buat perangkat baru, dan unduh bundle baru dari Core yang
   sama. Catat UUID lengkap perangkat lama.
4. Buka menu 7 pada terminal lain. Masukkan path bundle dan UUID lama
   yang diminta. Installer akan menolak konfigurasi/path yang tidak aman
   atau kredensial pengganti yang tidak valid.
5. Tinjau jumlah antrean yang ditampilkan:

   | Kondisi | Tindakan |
   | --- | --- |
   | Masih perlu mengirim event lama | Tekan Enter untuk batal; rekonsiliasi dengan admin. |
   | Jumlah pending dan dead-letter diketahui; siap mengarsipkan | Ketik `ARCHIVE`. |
   | Jumlah tidak bisa diverifikasi | Tekan Enter; periksa penyebab. Gunakan `ARCHIVE ANYWAY` hanya dengan persetujuan admin bahwa event lama mungkin tidak tersinkron. |
   | Agent/SQLite masih aktif | Berhenti; matikan agent dan tutup pemakai SQLite, lalu ulangi menu 7. |

6. Jika berhasil, file SQLite lama, sidecar terkait, dan cache perangkat
   lama dipindah ke folder `state-archive-*` dalam direktori data privat
   instalasi. Konfigurasi sekarang menunjuk UUID baru. Agent baru membuat
   antrean SQLite baru; **arsip lama tidak diputar ulang dengan device baru**.
   Absensi yang sebelumnya tercatat di Core tetap tersimpan.
7. Matikan stack, periksa/pilih kembali webcam bila diperlukan, lalu nyalakan
   dengan menu 2. Pastikan device baru Online dan preview bergerak. Untuk
   menolak startup tanpa kamera, jalankan `start --require-camera` pada
   launcher Python sesuai mode. Cek enrollment/kiosk dengan data sintetis
   dan kalibrasi sebelum menggunakan presensi nyata.

Arsip adalah data sensitif. Simpan sesuai kebijakan sekolah; jangan hapus,
edit, atau menyalin SQLite lama ke antrean baru untuk memulihkan event.
Apabila device lama sudah dicabut, event yang belum terkirim memerlukan
rekonsiliasi oleh admin, bukan replay otomatis dengan kredensial baru.

### Troubleshooting penggantian

| Gejala | Solusi |
| --- | --- |
| Pairing biasa menolak existing outbox | Gunakan menu 7 setelah memenuhi prasyarat di atas. |
| Core tidak dapat memverifikasi device baru | Cek Core hidup di menu 5, URL bundle sesuai port, perangkat aktif, dan bundle baru berasal dari Core yang sama. |
| Old UUID atau path tidak cocok | Periksa apakah checkout, mode, dan akun Windows sama. Jangan mengubah lokasi data/SQLite secara manual. |
| Ada pesan setup journal/recovery | Jangan start agent. Minta admin menjalankan recovery installer terhadap config dan token instalasi yang sama. Jangan hapus journal atau arsip. |
| Perangkat terpasang tetapi readiness gagal | Periksa model, konfigurasi, kamera, Core dan log. Jika aktivasi berhasil, jangan ulangi replacement; periksa binding baru dan perbaiki readiness. |

Jika perlu pemulihan journal, jalankan dari checkout yang sama dan dalam
terminal privat, ketika agent berhenti. Gunakan interpreter venv instalasi
serta path config dan token yang benar dari instalasi tersebut:

```powershell
& $pythonVenv scripts/apply_device_setup.py --config $configPath --token-file $tokenPath --recover-only
```

Isi ketiga variabel path sesuai instalasi, tanpa membaca atau membagikan isi
berkas rahasia. Perintah ini hanya memulihkan transaksi setup yang terputus,
bukan mengganti identitas atau memulihkan absensi. Bila recovery menolak,
jangan paksa reset; pertahankan data untuk pemeriksaan admin.

### Preview kiosk

Kiosk memperlihatkan mesh 478 titik bila satu wajah cocok dengan kamera
berpasangan, frame segar dan sesi aktif. Mesh visual hanya berada di browser,
maksimum 4 FPS, tidak menentukan presensi; fallback kotak tetap tersedia.

### Uji ulang penggantian (developer / UAT)

Tes integrasi Windows menggunakan Core API asli melalui HTTP loopback,
database Core in-memory yang terisolasi, data perangkat sintetis, dan
EventOutbox SQLite asli dalam direktori sementara. Tidak menjalankan kamera,
agent produksi atau mengakses database sekolah. Gunakan venv development
dengan dependensi API dan pytest terpasang (lihat requirements-dev.txt):

```powershell
python -m pytest -q apps/api/tests/test_windows_replacement_live.py
```

Jalankan dari root repository. Tes ini mencakup mode native dan Docker,
penolakan database yang masih terbuka, kredensial baru tidak valid, batal
arsip, pengarsipan byte-for-byte, antrean baru kosong, serta heartbeat
perangkat baru. Pengujian hardware dan akurasi di lab tetap diperlukan.

## 5. Autostart opsional

Dari menu Presensi.cmd, pilih mode, lalu menu 8 untuk mendaftarkan tugas saat
login akun Windows ini. Tugas berjalan dengan hak akses biasa. Menu 9/10/11
menyalakan, menghentikan, dan memeriksa tugas; menu 12 menghapus pendaftaran
setelah runtime berhenti. Jangan jalankan manual dan autostart bersamaan.
Autostart tidak berjalan sebelum login, bukan Windows Service. Uji reboot
dan login dengan izin pengelola lab. Pada Docker, Docker Desktop dan WSL2
harus dapat aktif pada akun tersebut.

Untuk produksi, gunakan konfigurasi HTTPS, backup/restore terverifikasi,
persetujuan model, kalibrasi dan UAT hardware di lab. Jangan membuka stack
development ini ke LAN atau internet.


## Profil Central Docker lokal

Klik Presensi.cmd dan pilih **AI Web Central (browser)**. Opsi AI Central (STB) masih eksperimental dan tidak digunakan untuk capstone.
Menu menawarkan Setup, Start, Stop, Status, Restart, Aktifkan dan Nonaktifkan
autostart Docker. Kedua profil central tidak menggunakan launcher native Edge.
Default web http://127.0.0.1:19002, Core 19000, AI 19001, PostgreSQL 19003.
Semua port terikat loopback. Ini untuk demo lokal, bukan origin publik atau
gateway STB eksternal; gunakan runbook produksi untuk pemasangan di lab.

Satu checkout central memakai satu profil dan satu project Compose tersendiri.
Gunakan checkout lain untuk profil berbeda; stop instalasi lama terlebih dahulu.
State dan runtime.env berada di LocalAppData/PresensiCentralLocal/<project>/.
Setup membuat password admin acak hanya pada database baru, simpan file ini
secara privat dan ganti password pertama saat login. Jangan unggah runtime.env.
Model yang sudah diverifikasi dapat dipakai untuk evaluasi; approval capture
selalu false pada launcher demo. Jika model belum ada, ikuti docs/models.md.

CLI: py -3 scripts/windows-central-docker.py setup --profile web-central
(opsi --base-port 19000 pada setup pertama). Ganti action dengan start, stop,
status, restart, autostart-on, autostart-off sesuai kebutuhan. Profil central
memakai --profile central. Autostart-on memakai restart policy unless-stopped;
Docker Desktop harus disetel start saat login Windows. Stop manual tetap
menghentikan container setelah reboot sampai Start berikutnya. Tidak ada
pendaftaran Scheduled Task central atau Windows Service; native hanya Edge.
