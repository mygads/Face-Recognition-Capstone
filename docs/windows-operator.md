# Panduan cepat operator Windows (AI Edge lokal)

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
  Alternatif offline: `py -3 scripts/windows-native-edge.py setup --auto-postgres --pg-archive "D:\\postgresql-16.16-2-windows-x64-binaries.zip"`.
- Siapkan koneksi internet untuk Python/npm, model dan Docker image. Model
  YuNet/SFace untuk evaluasi memerlukan persetujuan lisensi dan kalibrasi
  sebelum penggunaan operasional. Web/API bisa diperiksa tanpa kamera.

Clone checkout baru bila memilih mode baru; database Docker/native berbeda
dan tidak otomatis dipindahkan. Jangan hapus volume atau state untuk ganti mode.

```powershell
git clone --branch main https://github.com/mygads/Face-Recognition-Capstone.git
cd Face-Recognition-Capstone
```

Klik **Presensi.cmd** lalu pilih mode dan menu **1. Setup pertama dan nyalakan**.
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

Untuk restart, gunakan menu 13 atau matikan, pastikan runtime berhenti, lalu nyalakan kembali.
Launcher hanya menghentikan proses/project miliknya dan **tidak menghapus
volume atau database**. Biarkan terminal start tetap terbuka. Start harian
tidak mengulang instalasi, migrasi, atau bootstrap. Setup/upgrade eksplisit
dilakukan setelah runtime berhenti dan backup sesuai kebijakan.

Docker terkelola memakai project tetap per checkout, berbeda dari launcher
lama `Mulai-Presensi-Lokal.cmd`. Jika checkout sudah mempunyai project lama,
gunakan launcher asal atau checkout terpisah; jangan menimpa volume.

## 4. Pasangkan atau ganti perangkat

1. Nyalakan stack tanpa kamera dari menu 5 (matikan runtime yang sedang
   berjalan dahulu). Buat lab/perangkat AI Edge di dashboard dan unduh bundle
   Core lokal sesuai alamat pada tabel atau port konfigurasi.
2. Menu 6 pada jendela Presensi.cmd lain untuk pairing. Setelah selesai,
   hentikan runtime dan mulai kembali. Periksa status Online dan preview
   bergerak; status ready software bukan validasi kamera fisik.
3. Webcam saja berubah: jangan cabut device, gunakan konfigurasi kamera.
   Native: stop lalu `py -3 scripts/windows-native-edge.py camera-configure`.
   Docker: gunakan wizard installer dengan identitas yang sama setelah agent
   berhenti.
4. Device UUID berubah: tutup sesi, hentikan agent, rekonsiliasi event tertunda
   dengan kredensial lama sebelum pencabutan bila memungkinkan. Cabut device
   lama di dashboard, buat perangkat baru. Nyalakan web/API tanpa kamera.
   Gunakan menu 7, masukkan bundle dan UUID lama; tinjau jumlah event tertunda
   dan dead-letter, lalu konfirmasi `ARCHIVE` atau `ARCHIVE ANYWAY` bila jumlah
   tidak dapat diperiksa. Menekan Enter membatalkan. Arsip tidak direplay
   dengan device baru; jangan salin SQLite lama ke state baru.
   Bila penulisan konfigurasi atau token gagal, journal mencoba memulihkan
   konfigurasi dan antrean lama. Jika terjadi interupsi, jalankan recovery
   sesuai pesan sebelum mencoba kembali.
5. Verifikasi device baru Online, kamera test terpisah dari presensi,
   enrollment, dan kiosk dengan sesi sintetis.

Kiosk memperlihatkan mesh 478 titik bila satu wajah cocok dengan kamera
berpasangan, frame segar dan sesi aktif. Mesh visual hanya berada di browser,
maksimum 4 FPS, tidak menentukan presensi; fallback kotak tetap tersedia.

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
