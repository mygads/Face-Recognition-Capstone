# Presensi Praktikum Face Recognition

## 1. Apa ini

Sistem presensi praktikum SMA: guru membuka sesi, kamera lab mengenali siswa
walk-through, Core API memutuskan presensi final. Tiga profil deployment eksklusif
memakai **satu recognition-core yang sama**:

- **AI_EDGE** (default): recognition berjalan di PC tiap laboratorium.
- **AI_CENTRAL**: STB di lab menjadi camera gateway, recognition berjalan di
  server AI pusat.
- **AI_WEB_CENTRAL**: guru/laboran memakai kamera browser HP/laptop;
  Core memvalidasi sesi dan AI Service melakukan inferensi di server.
  Tidak perlu agent kamera. Lihat [panduan AI Web Central](docs/ai-web-central.md).

Satu instalasi hanya boleh menjalankan satu profil. Model terpasang dan service
healthy tidak berarti siap menerima presensi biometrik; gunakan presensi manual
sampai kalibrasi, izin dan UAT lapangan terpenuhi.

Aturan inti: `recognition_events` (hasil pengenalan, selalu disimpan sebagai
audit) **bukan** `attendance_records` (hanya lahir setelah validasi sesi aktif,
snapshot roster, device, grace period, dan idempotency). Setiap sesi menyalin
snapshot roster kelas; grace period default 15 menit (bisa 0–1440). Hasil
ambigu tidak pernah auto-accept — sistem meminta retry frontal atau fallback
manual guru.

## 2. Arsitektur

```text
AI_EDGE: kamera lab -> agent + AI lokal -> Core API + PostgreSQL
AI_CENTRAL: kamera STB -> gateway -> AI server -> Core API + PostgreSQL
AI_WEB_CENTRAL: kamera browser -> Core API -> AI server privat
Ketiga profil: Core API -> dashboard guru / laboran / admin
```

Detail lengkap (profile, batas domain, preview pra-sesi, peta repo, alur
enrollment dan session-to-attendance): [docs/architecture/overview.md](docs/architecture/overview.md).

Stack: Vue 3 + Vite + TypeScript · FastAPI + SQLAlchemy 2 + Alembic ·
PostgreSQL 16 · Python + OpenCV + ONNX Runtime via `libs/recognition-core`.

## 3. Mulai dari clone GitHub

### Windows: mulai dengan satu klik (AI Edge terkelola)

Untuk satu PC Windows yang menjalankan web, Core API, database, dan kamera uji,
gunakan **Presensi.cmd**. Ini adalah launcher lokal/loopback, bukan deployment
production. Siapkan Git, Python 3.11+ dengan perintah `py -3`, dan Node.js/npm
sesuai [package.json](apps/web/package.json). Untuk mode Docker, siapkan juga
Docker Desktop (WSL2, Linux containers); untuk native, PostgreSQL 16 dapat
disiapkan otomatis oleh launcher.

```powershell
git clone --branch main https://github.com/mygads/Face-Recognition-Capstone.git
cd Face-Recognition-Capstone
```

Klik dua kali `Presensi.cmd`, pilih **1 Tanpa Docker** atau **2 Dengan Docker**,
lalu pilih menu **1 Setup pertama dan nyalakan**. Setup menyiapkan dependensi
aplikasi, migrasi database, admin development pada database kosong, dan
model browser yang checksum-nya diverifikasi.

| Kegiatan | Menu di Presensi.cmd |
| --- | --- |
| Setup awal | 1 |
| Nyalakan / matikan / status | 2 / 3 / 4 |
| Nyalakan tanpa kamera | 5 |
| Pairing awal / penggantian perangkat | 6 / 7 |
| Pasang autostart setelah login | 8 |
| Start / stop / status autostart | 9 / 10 / 11 |
| Hapus autostart | 12 |
| Restart manual | 13 |

| Mode | Web default | Core API default |
| --- | --- | --- |
| Native | http://127.0.0.1:15173 | http://127.0.0.1:18000 |
| Docker terkelola | http://127.0.0.1:5173 | http://127.0.0.1:8000 |

Baca [panduan operator Windows](docs/windows-operator.md) untuk shortcut CMD,
akun awal, pemilihan port, pairing, [penggantian perangkat dan antrean
SQLite](docs/windows-operator.md#penggantian-perangkat-dan-antrean), autostart,
dan pemecahan masalah. Jangan mencampur launcher lama dan launcher terkelola
pada checkout/port yang sama atau menghapus volume untuk mengganti mode.
Peralihan mode menggunakan checkout berbeda; migrasi data memerlukan
backup/restore tersendiri.

### Pilih profil dan lokasi deployment

| Profil | Cara instalasi yang tersedia |
| --- | --- |
| AI Edge | Presensi.cmd: Docker atau native, setup/start/stop/status/autostart terkelola |
| AI Central | Presensi.cmd > AI Central: Docker demo lokal, setup/start/stop/status/restart/autostart Docker |
| AI Web Central | Presensi.cmd > AI Web Central: Docker demo lokal, setup/start/stop/status/restart/autostart Docker; lihat panduan produksi terisolasi |

Untuk dua profil central, launcher Windows menggunakan project Docker lokal dan environment privat terpisah, port web default 19002. Autostart Docker memakai restart policy dan memerlukan Docker Desktop start saat login. Native hanya didukung untuk Edge; jangan mencampur profil atau checkout. Lihat [panduan operator](docs/windows-operator.md#profil-central-docker-lokal).

### Pilih lokasi deployment AI Edge

| Lokasi | Cara menjalankan |
| --- | --- |
| Satu PC Windows, tanpa Docker | [Launcher native](docs/windows-native-edge.md) |
| Satu PC Windows, dengan Docker | [Launcher Docker terkelola](docs/windows-operator.md) |
| PC kamera lab dengan Core sekolah terpisah | [Panduan Windows lab](docs/windows-lab-pilot.md); tidak perlu Docker/database di PC kamera. |

### Instalasi Docker manual (Ubuntu atau launcher Windows lama)

Bagian ini merupakan alternatif untuk pengguna Linux atau checkout Windows
yang sebelumnya sudah memakai `scripts/start-local.py` / `Mulai-Presensi-Lokal.cmd`.
Untuk instalasi Windows baru, gunakan menu Presensi.cmd di atas.

Prasyarat: Git, Python 3.11+, Node.js/npm sesuai
[`apps/web/package.json`](apps/web/package.json), dan Docker Compose v2
yang mendukung `docker compose up --wait --wait-timeout`.
Di Windows, mulai Docker Desktop dengan backend WSL2 dan mode Linux
containers. Di Ubuntu, mulai Docker Engine dengan plugin Compose.
Pastikan `git --version`, `docker compose version`, `node --version`, dan
`npm --version` berhasil sebelum mulai.

Contoh di bawah memakai direktori baru dan port default. Jangan lanjut dengan
port atau proyek Compose yang sama jika stack lain sudah menggunakan
komputer/Docker Engine ini. Lihat [cara memisahkan proyek dan
data UAT](docs/windows-lab-pilot.md#pisahkan-stack-server-uat).

```powershell
# Windows: development AI Edge + wizard kamera lokal
git clone --branch main --single-branch https://github.com/mygads/Face-Recognition-Capstone.git
cd Face-Recognition-Capstone
git rev-parse HEAD
py -3 scripts/start-local.py --edge --compose-project presensi-local-dev --windows-edge-setup
```

Untuk cara development lama tanpa wizard dan tanpa password acak otomatis,
jalankan perintah yang sama tanpa `--windows-edge-setup`. Jangan gunakan kedua
perintah bersamaan pada port/proyek yang sama. Pada jalur opt-in, bila
`--compose-project` tidak diberikan, nama proyek dihitung dari lokasi clone;
pakai perintah berhenti bernama proyek yang dicetak launcher.

```bash
# Ubuntu
git clone --branch main --single-branch https://github.com/mygads/Face-Recognition-Capstone.git
cd Face-Recognition-Capstone
git rev-parse HEAD
python3 scripts/start-local.py --edge --compose-project presensi-local-dev
```

Bila mengikuti rilis yang sudah disetujui, checkout SHA rilis itu sebelum
startup dan simpan SHA di catatan UAT. Profile `--edge` menyiapkan Core API,
Postgres, dan Vite; proses kamera Edge di PC lab terpisah. Run pertama
menghasilkan rahasia lokal di `.env` (jangan commit), migrasi, dan bootstrap
akun kosong. Sebelum membuka Vite, startup menunggu pemeriksaan kesehatan
stack Compose yang sama setelah migrasi/bootstrap, maksimal 120 detik.
Jika gagal, ikuti perintah `docker compose ... ps` yang ditampilkan;
jangan hapus volume. Pemeriksaan ini tidak membuktikan kamera, model,
atau presensi otomatis siap. Bila unduhan model tertunda, UI/API tetap bisa diperiksa;
pendaftaran/pengenalan tidak dianggap siap. Setup Windows terkelola/wizard dan build produksi mewajibkan aset
Face Landmarker terverifikasi. Jalur Vite development biasa (`npm run dev`)
masih mengizinkan fallback tanpa mesh bila aset belum ada dan unduhan gagal;
ini bukan bukti bahwa setup terkelola telah selesai. Berkas model yang sudah ada tetapi
rusak tidak dipakai saat unduh penggantinya gagal.

Buka URL loopback yang ditampilkan Vite (default
`http://127.0.0.1:5173`, API default `http://127.0.0.1:8000`). Stack ini
hanya untuk development; jangan diteruskan ke LAN, tunnel atau Internet.

### Verifikasi instalasi bersih AI Edge di Windows

Gunakan clone khusus uji dan Docker Desktop Linux containers/WSL2. Dari folder
induk yang belum memiliki direktori di bawah, ganti pin dengan SHA **40
karakter** dari rilis/branch yang sudah disetujui. Jika port default terpakai atau Docker
tidak terhubung, jangan hentikan stack lain; ikuti panduan [isolasi UAT](docs/windows-lab-pilot.md#pisahkan-stack-server-uat).

```powershell
$approvedSha = '<SHA-40-karakter-yang-disetujui>'
$approvedRef = 'main' # Ganti dengan nama branch rilis yang disetujui jika belum di main.
$project = 'presensi-edge-clean-uat'
if ($approvedSha -cnotmatch '^[0-9a-f]{40}$') { throw 'Isi SHA rilis yang disetujui.' }
if ($env:DOCKER_HOST) { throw 'Jangan pakai DOCKER_HOST untuk UAT lokal.' }
$dockerContext = docker context show
if ($LASTEXITCODE -ne 0) { throw 'Konteks Docker tidak terbaca.' }
$dockerEndpoint = docker context inspect --format '{{.Endpoints.docker.Host}}' $dockerContext
if ($LASTEXITCODE -ne 0 -or $dockerEndpoint -notlike 'npipe:////./pipe/*') { throw 'Pilih konteks Docker Desktop lokal.' }
$dockerOS = docker info --format '{{.OSType}}'
if ($LASTEXITCODE -ne 0 -or $dockerOS -ne 'linux') { throw 'Docker Desktop Linux containers belum siap.' }
if (Get-NetTCPConnection -State Listen -ErrorAction Stop |
    Where-Object { $_.LocalPort -in @(5432, 8000, 5173) }) {
  throw 'Port default sedang dipakai. Jangan timpa stack lain.'
}
$containers = docker ps -a -q --filter "label=com.docker.compose.project=$project"
if ($LASTEXITCODE -ne 0) { throw 'Inventaris container gagal.' }
$volumes = docker volume ls -q --filter "label=com.docker.compose.project=$project"
if ($LASTEXITCODE -ne 0) { throw 'Inventaris volume gagal.' }
if ($containers -or $volumes) { throw 'Gunakan nama proyek UAT yang belum dipakai.' }
if (Test-Path -LiteralPath 'Face-Recognition-Capstone-uat') { throw 'Gunakan folder baru.' }
git clone --branch $approvedRef --single-branch https://github.com/mygads/Face-Recognition-Capstone.git Face-Recognition-Capstone-uat
if ($LASTEXITCODE -ne 0) { throw 'Clone gagal.' }
Set-Location -LiteralPath 'Face-Recognition-Capstone-uat'
$head = git rev-parse HEAD
if ($LASTEXITCODE -ne 0 -or $head -cne $approvedSha) { throw 'SHA clone tidak sesuai.' }
py -3 scripts/start-local.py --edge --skip-model-download --compose-project $project --windows-edge-setup
```

Untuk smoke DB/UI saja, tutup jendela wizard kamera saat meminta path bundle.
`--skip-model-download` tidak mengunduh YuNet/SFace. Docker/npm/overlay browser
masih dapat mengakses sumber dependensi; ini **bukan** instalasi offline. Launcher
menginisialisasi PostgreSQL, menjalankan `alembic upgrade head`, seed role,
bootstrap ADMIN development, dan menunggu stack sehat sebelum Vite.
Dari terminal lain di root clone uji, pakai **nama proyek yang sama**:

```powershell
$project = 'presensi-edge-clean-uat'
docker compose --project-name $project ps
if ($LASTEXITCODE -ne 0) { throw 'Status Compose tidak terbaca.' }
docker compose --project-name $project exec -T api alembic current
if ($LASTEXITCODE -ne 0) { throw 'Revisi database tidak terbaca.' }
docker compose --project-name $project exec -T api alembic heads
if ($LASTEXITCODE -ne 0) { throw 'Revisi target tidak terbaca.' }
(Invoke-RestMethod 'http://127.0.0.1:8000/api/v1/health' -TimeoutSec 5).status
```

Revisi `current` harus cocok dengan `heads`; health harus `ok`. Health hanya
membuktikan proses API, bukan autentikasi, sehingga verifikasi login di bawah
juga wajib. Setelah selesai, hentikan agent di jendela kamera jika sempat
dijalankan, tekan Ctrl+C pada Vite, lalu jalankan
`py -3 scripts/dev.py dev-down --compose-project $project`; jangan hapus volume.
Saat menguji restart, gunakan ulang proyek UAT yang sama dan pastikan password
baru masih berlaku.

Port alternatif, hanya pada clone/proyek lokal khusus: set `API_PORT=58000`
dan `POSTGRES_PORT=55432` di `.env` lokal (salin `.env.example` bila belum ada),
lalu untuk web gunakan `--web-port 55173`:

```powershell
py -3 scripts/start-local.py --edge --compose-project presensi-edge-clean-uat --windows-edge-setup --web-port 55173
```

Cek port aktual bebas terlebih dahulu. UI di `http://127.0.0.1:55173` memakai
Core `http://127.0.0.1:58000`; sesuaikan health dan Core URL yang ditulis ke
bundle. Gunakan konteks Docker Desktop lokal, tanpa `DOCKER_HOST`, pengalihan
Compose, atau override `PRESENSI_BOOTSTRAP_PASSWORD` dari shell.

### Akun awal dan penggantian kata sandi

Untuk database development kosong, email awalnya `admin@local.test`.
Native: ikuti [cara melihat password awal native](docs/windows-native-edge.md#login-pertama).
Pada Docker terkelola (atau launcher lama dengan `--windows-edge-setup`),
setup membuat password sementara acak jika
`PRESENSI_BOOTSTRAP_PASSWORD` kosong. Nilainya disimpan di `.env` yang diabaikan
Git, **bukan** dicetak ke log startup. Bila nilai sudah diatur di `.env`,
jalur ini memakainya, bukan menggantinya. Untuk menampilkan **hanya** nilai
password acak tadi, jalankan sendiri dari root clone di terminal privat
(tanpa rekam layar/transcript), jangan salin ke chat:

```powershell
(Get-Content -LiteralPath .env -Encoding UTF8 | Where-Object { $_ -cmatch '^PRESENSI_BOOTSTRAP_PASSWORD=' } | Select-Object -Last 1) -creplace '^PRESENSI_BOOTSTRAP_PASSWORD=', ''
```

Jangan tampilkan seluruh `.env`. Jalur development **tanpa** flag itu masih
memakai `1234abcd` bila override kosong/tidak diatur, atau nilai
`PRESENSI_BOOTSTRAP_PASSWORD` yang dipasang operator sebelum bootstrap.
Pada database lama, isi `.env` bukan bukti password akun saat ini: proses
startup tidak mereset akun. Setelah mengganti password, simpan password baru
di pengelola kata sandi. Jangan simpan password baru di konfigurasi bootstrap;
bila startup opt-in membuat ulang nilai sementara yang kosong, nilai itu tidak
dapat mereset database berisi akun.

1. Masuk dengan akun awal dari browser lokal. Ganti password saat diminta
   (12–128 karakter, harus berbeda dari yang lama).
2. Masuk kembali dengan password baru; pastikan menu **Akun Staf** bisa
   dibuka sebagai ADMIN, lalu cek bahwa password lama ditolak sekali.
3. Untuk database yang sudah punya akun, bootstrap dilewati; startup tidak
   membuat ADMIN tambahan, menampilkan password, atau mengatur ulang akun.
   Gunakan kredensial yang berlaku atau prosedur pemulihan; **jangan hapus
   volume**. Tidak ada akun bawaan guru/laboran.
4. Production tidak memakai akun atau password bootstrap tersebut. Admin
   dibuat sesudah migrasi dan seed role melalui CLI `presensi_api.auth.create_user`
   pada Core production, dengan email yang ditentukan operator dan password
   minimal 12 karakter yang dimasukkan dua kali lewat prompt tersembunyi.
   CLI itu tidak mengeluarkan password sementara dan tidak memaksa rotasi awal.
   Lihat [runbook produksi](docs/deployment.md#3-runbook-ai_edge-server--pc-lab)
   dan [panduan akun staf](docs/first-run-access.md).

### Nyalakan ulang AI Edge di Windows setelah PC mati

Gunakan folder yang sama dengan instalasi awal. Jangan jalankan ulang setup,
seed admin, atau hapus volume hanya untuk menyalakan aplikasi.

| Instalasi awal | Setelah login Windows | Cara cek |
| --- | --- | --- |
| Lokal tanpa Docker | Klik dua kali **Mulai-Presensi-Tanpa-Docker.cmd**. Launcher menyalakan PostgreSQL, Core API dan web, serta agent jika sudah dipasangkan. | Klik **Cek-Presensi-Tanpa-Docker.cmd**. Ikuti [panduan setup dan autostart opsional setelah login](docs/windows-native-edge.md). |
| Docker terkelola | Klik **Mulai-Presensi-Docker.cmd**. | Klik **Cek-Presensi-Docker.cmd**. Untuk berhenti, klik **Matikan-Presensi-Docker.cmd**. |
| Docker launcher lama | Klik dua kali **Mulai-Presensi-Lokal.cmd**. Launcher menunggu Docker Desktop Linux, lalu menyalakan PostgreSQL, Core API, web, dan agent yang telah dipasangkan. Jika Docker Desktop belum siap, buka aplikasinya lalu ulangi. | Jalankan `docker compose --project-name presensi-local-dev ps` dari checkout dan buka alamat web yang dicetak launcher. Ganti nama proyek dengan yang dipakai saat setup. |
| PC yang hanya menjalankan kamera lab | Setelah pairing, klik dua kali **Mulai-Kamera-Lab.cmd**. PostgreSQL, Core API, dan web tetap berjalan di server sekolah, bukan di PC kamera. | Di panel perangkat, pastikan status **Online** dan preview bergerak sebelum presensi. |

Jika container Docker lama sudah dihapus, jalankan
`.\Mulai-Presensi-Lokal.cmd --compose-project presensi-local-dev` dengan nama
proyek yang sama seperti saat instalasi awal, agar volume yang masih ada
bisa dipakai kembali. Restart tidak mengembalikan volume yang sudah dihapus.

### Kamera lokal vs PC lab dengan Core sekolah

- **Lokal terkelola (native/Docker)**: jalankan menu 5, unduh bundle perangkat
  AI Edge uji dengan URL Core sesuai mode (lihat tabel di atas), dan gunakan
  menu 6 di jendela Presensi.cmd lain. Setelah pairing, stop dan start lagi.
  Untuk mengubah webcam tanpa mengganti identitas, ikuti konfigurasi kamera
  pada [panduan operator](docs/windows-operator.md).
  Jika device lama dicabut atau dihapus, gunakan
  [menu 7 dan review antrean](docs/windows-operator.md#penggantian-perangkat-dan-antrean),
  bukan pairing biasa atau penghapusan SQLite.
- **Lokal launcher lama**: tunggu Vite, ganti password, buat lab/perangkat **AI Edge uji**,
  lalu unduh bundle dengan Core URL persis `http://127.0.0.1:8000` (atau port
  API pilihan). Masukkan path bundle ke wizard di jendela lain. Jangan pakai
  bundle sekolah; jalur lokal memakai loopback dan menyimpan config/token/outbox
  per checkout di `%LOCALAPPDATA%\PresensiLocalDev`. Untuk setup lokal baru,
  default kamera adalah DirectShow, indeks 0, 640?480 dengan permintaan 30 fps.
  Ukur FPS aktual dan pilih indeks yang benar; wizard tidak menetapkan ambang
  biometrik. Perangkat, preview, dan pengenalan belum lulus hanya karena
  wizard terbuka.
- **PC kamera lab dengan Core sekolah yang sudah disetujui**: jangan jalankan
  stack development. Dari checkout rilis terpin dan setelah preflight HTTPS,
  jalankan satu baris di bawah dengan bundle **AI Edge milik PC dan lab itu**.
  Ini menyiapkan agent Windows foreground, bukan layanan produksi atau izin
  mengaktifkan presensi otomatis.

```powershell
& .\scripts\bootstrap-camera-device.ps1 -UseWorkingCopy -BundlePath $bundlePath
```

`$bundlePath` adalah path lokal ke berkas rahasia yang dikeluarkan Core sekolah.
Ikuti [pilot Windows](docs/windows-lab-pilot.md) untuk TLS, akses dan rollback.

Untuk berhenti pada launcher Docker lama, tekan Ctrl+C pada startup Vite,
lalu jalankan
`py -3 scripts/dev.py dev-down --compose-project presensi-local-dev`
(Windows) atau `python3 scripts/dev.py dev-down --compose-project presensi-local-dev`
(Ubuntu). Gunakan **nama proyek yang sama**; operasi ini tidak menghapus volume.

Readiness sebelum presensi nyata: model YuNet+SFace terprovisioning
(checksum-verified otomatis saat setup pertama); **threshold Top-1/margin
wajib dari kalibrasi lokal** di halaman **AI & kamera** (tanpa ini recognition
dijeda `waiting_for_calibration`); webcam lolos `presensi-camera-calibration`;
liveness contoh nonaktif — pakai kontrol sesi/fisik yang disetujui. Jangan
pakai data siswa nyata/minor untuk development; gunakan data sintetis atau
relawan dewasa yang menyetujui.

## 4. Cara pakai harian

**Guru:** buat jadwal (menu jadwal), buka sesi saat praktikum dimulai
(roster tersnapshot otomatis), pantau **dashboard live** (ringkasan hadir/
terlambat/belum tercatat, perangkat, 10 aktivitas terakhir via WebSocket),
tutup sesi manual bila perlu. Siswa yang gagal dikenali (kamera bermasalah,
retry berulang) ditandai manual lewat tombol per siswa yang belum tercatat.
Unduh laporan/ekspor CSV-XLSX (filter tanggal, kelas, lab, status; maks
50.000 baris per ekspor). Sesi yang masih berjalan tidak melaporkan siswa
sebagai absen dini.

**Admin/laboran:** kelola akun staf, master data (siswa/kelas/lab + impor
CSV/XLSX), enrollment wajah (4 frame per siswa, review, konfirmasi eksplisit,
lalu template terenkripsi),
perangkat kamera (registrasi + kredensial satu kali + setup bundle),
layar kiosk per lab (pairing device+lab + PIN sekali tampil di halaman
**Layar Presensi**, dibuka siswa di route `/presensi`), dan
kebijakan **AI & kamera** (kualitas, threshold terkalibrasi, burst STB).
Halaman guru tidak menampilkan internals AI atau embedding — hanya status,
nama roster, dan hasil final yang dikonfirmasi Core API.

## 5. Kalau error ke mana

Log aplikasi aman by design: tanpa raw image, embedding, token, password,
atau secret. Saat melapor, sertakan pesan error + kode + langkah reproduksi,
bukan payload mentah.

Cek mandiri:

```sh
python3 scripts/check.py          # gate wajib hijau (lint, type, unit)
curl --fail http://127.0.0.1:8000/health
curl --fail http://127.0.0.1:8000/api/v1/health
```

Webcam/kamera: `presensi-camera-calibration --list-cameras`, wizard
`configure-camera` di host kamera, halaman **Preview kamera** (AI_EDGE,
loopback host yang sama). Auth AI `503 auth_misconfigured` = device_tokens
belum dikonfigurasi (bukan error jaringan). `401/403` edge agent tidak
di-retry — perbarui kredensial perangkat.

Tandai `MANUAL HARDWARE TEST REQUIRED` dan jangan klaim hasil bila:
threshold belum dikalibrasi lokal, uji walk-through/frontal belum jalan di
hardware target, atau benchmark deployment belum diukur di PC/STB nyata.

## 6. Roadmap singkat

Sisa tugas manual (butuh hardware lab): **P0-5** kalibrasi threshold lokal ·
**P2-1** field test + benchmark hardware · **P2-2** sisa kamera fisik +
field test (Postgres live + Playwright parity sudah TERBUKTI via
`scripts/live-uat.py` pada database sintetis bersih). Detail status/pemilik:
[docs/backlog.md](docs/backlog.md).

Catatan: `docs/final-audit.md` (2026-10-02) sudah basi dan dihapus saat
konsolidasi docs; snapshot PASS-nya tercatat sebagai arsip di backlog, bukan
klaim berlaku kini. Ikuti gate [Quality checks](.github/workflows/quality.yml)
untuk commit yang sedang ditinjau, termasuk migrasi Postgres, lint/type/unit,
serta Playwright termasuk login dan dashboard melalui Core nyata dengan
akun sintetis pada database CI sementara. Hasil software tidak menggantikan uji kamera, rollback
installer, liveness, atau validasi presensi otomatis di lab.

Untuk PC kamera Windows yang diawasi operator, ikuti [Pilot AI Edge di Windows](docs/windows-lab-pilot.md). Panduan itu mencakup satu perintah dengan bundle, checklist, rollback dan fallback manual. Windows pilot bukan bukti siap produksi atau siap presensi wajah otomatis.

## 7. Link docs detail

| Butuh | Buka |
| --- | --- |
| Arsitektur + alur sistem | [docs/architecture/overview.md](docs/architecture/overview.md) |
| Auth, kontrak API, skema DB, master data, jadwal | [docs/architecture/fondasi-backend.md](docs/architecture/fondasi-backend.md) |
| Sesi, keputusan presensi, laporan, dashboard, enrollment | [docs/architecture/siklus-presensi.md](docs/architecture/siklus-presensi.md) |
| recognition-core, AI service, edge/STB agent | [docs/architecture/ai-inferensi.md](docs/architecture/ai-inferensi.md) |
| Registry + konfigurasi perangkat | [docs/architecture/perangkat-dan-konfigurasi.md](docs/architecture/perangkat-dan-konfigurasi.md) |
| Deployment 1 file (single-host, AI_EDGE, AI_CENTRAL/STB, tunnel) | [docs/deployment.md](docs/deployment.md) |
| Pengujian 1 file (lapangan, benchmark, privasi) | [docs/pengujian.md](docs/pengujian.md) |
| Model, lisensi, kalibrasi | [docs/models.md](docs/models.md) |
| Kontrol biometrik + retensi | [docs/security-and-privacy.md](docs/security-and-privacy.md) |
| Kamera dan model lokal | [docs/camera-usage.md](docs/camera-usage.md) |
| Windows lab AI Edge: preflight, setup, rollback, penerimaan | [docs/windows-lab-pilot.md](docs/windows-lab-pilot.md) |
| Lisensi Gentelella | [docs/licenses/](docs/licenses/) |
| Keputusan arsitektur | [docs/adr/](docs/adr/) |

Aturan stop (wajib tanya dulu): ganti pilihan framework · ubah kebijakan
penyimpanan biometrik · expose endpoint biometrik publik · tambah face-recognition
SaaS cloud · ganti model berlisensi tak jelas · simpan image siswa by default.
Lihat [AGENTS.md](AGENTS.md).


### Kiosk dan preview identitas kamera (AI_EDGE)

- Kiosk berpasangan menampilkan hasil presensi pertama dari Core: nama, NIS/NISN,
  waktu/tanggal asli (WIB), dan status tepat waktu atau terlambat. Jika siswa
  yang telah tercatat kembali terdeteksi oleh kamera yang sama, kartu menunjukkan
  bahwa presensi sudah dilakukan; catatan pertama tidak ditimpa.
- Buka **Preview Kamera > Preview identitas** sebagai ADMIN atau LABORANT
  yang ditugaskan pada lab. Galeri siswa terdaftar dari semua kelas aktif
  dapat dipakai tanpa sesi praktikum terbuka. Identitas hanya ditampilkan untuk
  pencocokan terkalibrasi, satu wajah yang jelas pada satu waktu; bukan
  untuk mengenali orang di luar pendaftaran atau melakukan pelacakan massal.
- Preview identitas tidak mengirim event presensi dan tidak menyimpan
  hasil preview. Jika sesi aktif, pipeline presensi tetap berjalan terpisah
  dengan roster sesi; hanya Core memutuskan hasilnya.
- **Uji kamera** merupakan mode diagnostik terpisah yang menjeda presensi
  otomatis selama aktif. Keluar dari mode ini sebelum pelaksanaan presensi.
- Akses galeri preview memerlukan kredensial perangkat serta otorisasi
  operator yang masih berlaku; galeri sementara hanya di RAM. Kiosk hanya
  menunjukkan satu hasil singkat, bukan roster. Penggunaan nama dan NIS/NISN
  pada layar lab harus sesuai kebijakan privasi sekolah.
- Kalibrasi, persetujuan penggunaan biometrik, dan pengujian kamera fisik
  tetap wajib sebelum deployment. Lihat [Arsitektur](docs/architecture/overview.md)
  dan [Kiosk realtime](docs/kiosk-realtime.md).


## AI Web Central (browser camera)

Third deployment profile: [setup, safety gates, and testing](docs/ai-web-central.md). Run `py -3 scripts/start-local.py --profile web-central` for a local Docker-backed pilot. Existing AI Edge and STB profiles remain separate.
