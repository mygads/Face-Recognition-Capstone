# Presensi Praktikum Face Recognition

## 1. Apa ini

Sistem presensi praktikum SMA: guru membuka sesi, kamera lab mengenali siswa
walk-through, Core API memutuskan presensi final. Dua profile deployment
memakai **satu recognition-core yang sama**:

- **AI_EDGE** (default): recognition berjalan di PC tiap laboratorium.
- **AI_CENTRAL**: STB di lab menjadi camera gateway, recognition berjalan di
  server AI pusat.

Aturan inti: `recognition_events` (hasil pengenalan, selalu disimpan sebagai
audit) **bukan** `attendance_records` (hanya lahir setelah validasi sesi aktif,
snapshot roster, device, grace period, dan idempotency). Setiap sesi menyalin
snapshot roster kelas; grace period default 15 menit (bisa 0–1440). Hasil
ambigu tidak pernah auto-accept — sistem meminta retry frontal atau fallback
manual guru.

## 2. Arsitektur

```text
kamera lab -> edge-agent / STB gateway -> Core API + PostgreSQL -> dashboard guru
                     AI_EDGE: inference di PC lab | AI_CENTRAL: inference di server pusat
```

Detail lengkap (profile, batas domain, preview pra-sesi, peta repo, alur
enrollment dan session-to-attendance): [docs/architecture/overview.md](docs/architecture/overview.md).

Stack: Vue 3 + Vite + TypeScript · FastAPI + SQLAlchemy 2 + Alembic ·
PostgreSQL 16 · Python + OpenCV + ONNX Runtime via `libs/recognition-core`.

## 3. Mulai dari clone GitHub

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
# Windows
git clone --branch main --single-branch https://github.com/mygads/Face-Recognition-Capstone.git
cd Face-Recognition-Capstone
git rev-parse HEAD
py -3 scripts/start-local.py --edge --compose-project presensi-local-dev
```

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
pendaftaran/pengenalan tidak dianggap siap. Pada pengembangan lokal, bila
aset overlay mesh Face Landmarker belum ada dan server unduhan tidak
terjangkau, Vite tetap berjalan tanpa overlay setelah percobaan unduh
maksimal 10 detik. CI menjalankan build produksi; build tetap memerlukan
aset checksum-terverifikasi. Berkas model yang sudah ada tetapi
rusak tidak dipakai saat unduh penggantinya gagal.

Buka `http://127.0.0.1:5173` (API `http://127.0.0.1:8000`). Login awal:
`admin@local.test` / `1234abcd`, wajib ganti password (min 12 karakter).
Panduan membuat akun guru/laboran dan mengatur akses awal ada di
[docs/first-run-access.md](docs/first-run-access.md).

Login gagal — cek tiga hal ini dulu:

1. **Password salah.** Pakai `1234abcd` (bukan `123456789abcd` versi lama),
   atau nilai `PRESENSI_BOOTSTRAP_PASSWORD` di `.env` bila dioverride.
2. **Database sudah berisi akun.** Bootstrap tidak mereset akun yang ada.
   Gunakan kredensial yang berlaku atau ikuti alur pemulihan akun. Jangan
   menghapus volume Docker untuk mengatasi login.
3. **Belum ganti password pertama.** Ikuti redirect buat password baru, lalu
   masuk kembali. Jangan expose stack dev sebelum password diganti.

Untuk berhenti, tekan Ctrl+C pada startup Vite, lalu jalankan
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
