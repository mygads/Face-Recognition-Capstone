# AI Edge lokal di Windows tanpa Docker

Gunakan panduan ini bila **PostgreSQL, Core API, web, dan kamera uji**
berjalan pada Windows yang sama. Ini mode development/UAT di loopback,
bukan deployment server sekolah. Untuk PC yang hanya menjalankan kamera
dan terhubung ke Core sekolah, ikuti [panduan lab](windows-lab-pilot.md):
Docker, PostgreSQL, dan web tidak diperlukan di PC kamera.

## Setup pertama

Untuk instalasi satu klik, jalankan **Setup-Presensi-Tanpa-Docker.cmd** atau
menu native di **Presensi.cmd**. Jalur ini mengunduh distribusi PostgreSQL 16
portable dengan checksum terverifikasi jika PostgreSQL 16 lokal belum tersedia.
Ikuti [panduan operator](windows-operator.md). Langkah manual berikut tetap
didukung bila ingin memilih lokasi binary PostgreSQL sendiri.

1. Pasang Git, Python 3.11+ dengan launcher `py`, dan Node.js/npm sesuai
   [`package.json`](../apps/web/package.json). Siapkan [PostgreSQL 16 untuk
   Windows](https://www.postgresql.org/download/windows/) dari distribusi
   resmi. Folder `bin` harus berisi `initdb.exe`, `pg_ctl.exe` dan
   `postgres.exe`. Tidak perlu membuat Windows Service untuk database uji ini.
2. Untuk beralih dari Docker, buat checkout terpisah. Database kosong mode
   ini tidak mengambil atau menghapus data Docker. Jangan salin direktori
   data PostgreSQL atau berkas rahasia antar-mode. Pemindahan data harus
   pakai prosedur backup/restore dan verifikasi tersendiri.
3. Dari PowerShell biasa, clone proyek atau masuk ke checkout terpisah yang
   sudah ditinjau. Jalankan setup Windows sekali, dengan lokasi `bin` yang
   sesuai. Jangan jalankan ulang setup untuk restart.

```powershell
# Dua baris pertama hanya untuk instalasi dari checkout baru.
git clone --branch main --single-branch https://github.com/mygads/Face-Recognition-Capstone.git Face-Recognition-Capstone-Native
cd Face-Recognition-Capstone-Native
git rev-parse HEAD
py -3 scripts/windows-native-edge.py setup --pg-bin 'C:\Program Files\PostgreSQL\16\bin'
```

Siapkan akses unduh dependensi untuk setup awal. Setup menyiapkan lingkungan
lokal, migrasi database terisolasi dan admin development; jangan jalankan
ulang setup untuk sekadar menyalakan aplikasi. Jangan gunakan data siswa nyata.
Bila port bawaan sudah dipakai, pilih port bebas dengan `--pg-port`,
`--api-port`, dan `--web-port` **saat setup pertama**. Jangan menghentikan
stack lain. Jangan pindahkan checkout yang sudah dipasangkan tanpa rencana
pemindahan, karena data lokal terikat ke lokasi checkout.

### Login pertama

Gunakan email *development* **admin@local.test**. Setup menampilkan path
file `settings.json` di `%LOCALAPPDATA%\PresensiNativeEdge`. Untuk melihat
**hanya** kata sandi awal, jalankan di terminal privat tanpa screen sharing.
Ganti path contoh dengan yang dicetak setup:

```powershell
$settingsPath = '<path settings.json dari hasil setup>'
(Get-Content -LiteralPath $settingsPath -Raw | ConvertFrom-Json).bootstrap
```

Jangan kirim file atau nilai tersebut ke chat, commit, atau log. Ganti kata
sandi setelah pertama login. Nilai bootstrap bukan kata sandi akun setelah
diubah. Restart tidak menjalankan bootstrap, migrasi, atau seed lagi.

## Nyalakan lagi setelah PC mati

Login dengan akun Windows yang sama, lalu klik dua kali
**Mulai-Presensi-Tanpa-Docker.cmd** dari folder checkout. Tidak perlu
klik kanan Run as administrator. Biarkan jendela berjalan. Atau pakai:

```powershell
py -3 scripts/windows-native-edge.py start
```

Startup menyalakan PostgreSQL yang sudah ada, menunggu Core dan web siap,
lalu menjalankan agent jika kamera lokal sudah dipasangkan. Pada port bawaan,
buka `http://127.0.0.1:15173`; Core memakai `127.0.0.1:18000` dan PostgreSQL
`127.0.0.1:55432`. Jangan port-forward, memakai tunnel, atau membuka port ini
ke LAN. Pakai port yang disimpan saat setup, bukan membuat database baru,
bila instalasi sebelumnya memakai port berbeda.

```powershell
py -3 scripts/windows-native-edge.py status
py -3 scripts/windows-native-edge.py stop
```

Klik **Cek-Presensi-Tanpa-Docker.cmd** untuk pemeriksaan status tanpa memulai
ulang aplikasi. `stop` menghentikan instance lokal dengan rapi dari terminal
lain (atau tekan Ctrl+C di terminal yang menjalankan `start`). Jangan tutup
paksa proses `postgres.exe` atau menghapus data untuk menuntaskan restart.
Jika ada pesan port terpakai, jangan hentikan proses lain secara otomatis.

## Kamera lokal

Setelah stack lokal hidup, buat perangkat AI Edge uji dan unduh bundle dari
Core lokal. URL di bundle harus cocok dengan URL Core yang ditampilkan
startup (default `http://127.0.0.1:18000`). Jangan gunakan bundle sekolah.

```powershell
py -3 scripts/windows-native-edge.py camera-setup --bundle $bundlePath
```

Isi `$bundlePath` dengan path bundle sebelum menjalankan perintah. Pairing
native menyimpan binding; wizard kamera terpisah dijalankan melalui
`camera-configure` ketika stack berhenti. Restart stack agar hanya ada satu
proses kamera. Untuk menolak startup
tanpa kamera yang sudah dipasangkan, jalankan `start --require-camera`.
Pastikan perangkat **Online** dan preview bergerak. Status software tidak
menggantikan kalibrasi, pemeriksaan heartbeat, dan uji presensi di lab.
Jika kamera yang sudah dipasangkan eror dan kamu perlu akses web,
hentikan stack lalu nyalakan dengan `start --without-camera`; status
menunjukkan `Camera=Bypassed`. Untuk memilih kamera saat stack berhenti,
jalankan `py -3 scripts/windows-native-edge.py camera-configure`.
Setelah diperbaiki, hentikan dan jalankan `start --require-camera` lagi.

### Ganti perangkat

Untuk device yang sudah dicabut, gunakan menu 7 sesuai
[panduan penggantian perangkat dan antrean](windows-operator.md#penggantian-perangkat-dan-antrean).
Jangan ulangi pairing biasa atau hapus SQLite. Ganti webcam saja tidak
memerlukan pencabutan device; gunakan `camera-configure`.

## Autostart opsional

Pakai Windows Task Scheduler bawaan bila operator ingin aplikasi menyala
setelah **login**, bukan sebelum login. Tambahkan `-RequireCamera` saat
`Install` bila startup harus menolak konfigurasi kamera yang belum tersedia.
Tidak perlu memasang pembungkus service pihak ketiga. Setujui kebijakan Windows/IT yang berlaku. Jangan
pindahkan folder checkout atau akun Windows setelah task dibuat; hapus dan
daftarkan ulang task bila path berubah.

```powershell
& .\scripts\windows-native-edge-autostart.ps1 -Action Install -WhatIf
& .\scripts\windows-native-edge-autostart.ps1 -Action Install
& .\scripts\windows-native-edge-autostart.ps1 -Action Start
& .\scripts\windows-native-edge-autostart.ps1 -Action Status
& .\scripts\windows-native-edge-autostart.ps1 -Action Stop
& .\scripts\windows-native-edge-autostart.ps1 -Action Remove
```

Jangan gunakan shortcut manual ketika task sudah menjalankan stack. Lepas
autostart dengan `Remove` setelah berhenti; ini tidak menghapus database.
Task ini bukan Windows Service. Jika PC kamera lab memakai server terpisah,
jangan pakai task all-in-one ini pada PC kamera.

## Checklist setelah setup dan restart

- Pastikan state database, Core dan web sehat, lalu masuk dengan akun yang
  sudah dipakai sebelumnya. Buat satu data sintetis, hentikan stack, nyalakan
  lagi dan pastikan data itu masih ada.
- Pada mesin dengan kamera, pastikan hanya satu agent, perangkat **Online**
  dan preview menerima frame baru. Jika gagal, baca status dan log lokal.
- Bila mengaktifkan autostart, lakukan uji keluar/masuk Windows dan reboot
  yang disetujui. Pastikan hasil sama tanpa menjalankan setup ulang. Cek
  `Status` dan log, bukan hanya status task `Running`. Untuk status aplikasi,
   gunakan juga `py -3 scripts/windows-native-edge.py status` dari folder repo.
