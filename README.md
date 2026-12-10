# Presensi Praktikum Face Recognition

Sistem presensi praktikum SMA berbasis kamera dengan keputusan kehadiran
terpusat, pengelolaan jadwal, enrollment, laporan, dan presensi manual.

## Profil deployment

| Profil | Capture | Inferensi | Panduan |
| --- | --- | --- | --- |
| AI_EDGE (default) | Agent PC lab | PC lab | [Windows operator](docs/windows-operator.md) / [Deployment](docs/deployment.md) |
| AI_CENTRAL | Gateway STB | Server pusat | [Deployment STB](docs/deployment.md#4-runbook-ai_central--stb_gateway) |
| AI_WEB_CENTRAL | Browser HP/laptop | Server privat | [Web Central](docs/ai-web-central.md) |

Pilih satu profil per instalasi. Ketiganya menggunakan recognition-core dan
aturan presensi Core API yang sama. Web Central tidak memerlukan agent kamera.

## Arsitektur

```mermaid
flowchart LR
  E[PC lab / AI Edge] --> C[Core API]
  S[STB gateway] --> A[AI Service]
  A --> S
  S --> C
  B[Browser Web Central] --> C
  C --> A
  A --> C
  C --> D[(PostgreSQL)]
  W[Dashboard Vue] --> C
```

Vue 3, Vite, TypeScript; FastAPI, SQLAlchemy, Alembic, PostgreSQL 16;
Python, OpenCV dan ONNX Runtime. Core memvalidasi sesi, snapshot roster,
otorisasi dan idempotensi sebelum mencatat presensi. Hasil inferensi bukan
catatan kehadiran. Preview identitas tidak mencatat presensi.

## 3. Mulai dari clone GitHub

### Windows

Siapkan Git, Python 3.11+, Node/npm sesuai
[package.json](apps/web/package.json), serta Docker Desktop dengan WSL2 jika
memilih Docker.

```powershell
git clone --branch main https://github.com/mygads/Face-Recognition-Capstone.git
cd Face-Recognition-Capstone
.\Presensi.cmd
```

Pilih profil, lalu setup pertama. AI Edge mendukung native dan Docker;
kedua profil Central menggunakan Docker lokal. Launcher menyediakan
start, stop, status dan pengaturan autostart. Ikuti
[panduan Windows](docs/windows-operator.md) dan
[native Edge](docs/windows-native-edge.md) untuk port, pairing, pergantian
perangkat dan pemulihan antrean. Jangan menghapus volume untuk mengganti profil.

### Ubuntu atau pengembangan manual

```bash
git clone --branch main https://github.com/mygads/Face-Recognition-Capstone.git
cd Face-Recognition-Capstone
python3 scripts/start-local.py --profile web-central --compose-project presensi-local-dev
```

Ganti profil menjadi `edge` atau `central` sesuai kebutuhan. Pada Windows,
gunakan `py -3` sebagai pengganti `python3`. Development hanya pada loopback.
Untuk berhenti, hentikan Vite dengan Ctrl+C lalu jalankan:

```bash
python3 scripts/dev.py dev-down --compose-project presensi-local-dev
```

Gunakan nama proyek yang sama dengan startup. Untuk deployment sekolah,
ikuti [runbook produksi](docs/deployment.md); jangan expose Vite/dev stack.

### Akun awal dan penggantian kata sandi

Akun development kosong menggunakan `admin@local.test`. Ikuti
[panduan Windows](docs/windows-operator.md) untuk password sementara sesuai
mode. Pada Docker terkelola, baca hanya nilai `PRESENSI_BOOTSTRAP_PASSWORD`
di file .env privat. Mode development manual lama dapat menggunakan default
bootstrap jika tidak dioverride. Ganti password saat diminta (minimal 12
karakter). Setup ulang tidak mereset akun existing. Production membuat akun awal secara interaktif melalui CLI
`presensi_api.auth.create_user` setelah migrasi dan seed role; lihat
[deployment](docs/deployment.md). Panduan [akun staf](docs/first-run-access.md)
menjelaskan akses development dan pengelolaan staf.

## Penggunaan harian

1. Admin/laboran berwenang menyiapkan lab, kelas, siswa, enrollment dan jadwal.
2. Guru membuka sesi sesuai jadwal atau kebijakan pembukaan yang berlaku.
3. Operator membuka kamera/kiosk sesuai profil. Untuk Web Central, buka
   /presensi, pilih lab dan masukkan PIN. Kamera browser memerlukan izin.
4. Peserta melakukan presensi satu per satu. Jika gagal, coba kembali;
   presensi yang sudah tercatat tidak ditimpa.
5. Guru memeriksa roster, menggunakan presensi manual bila diperlukan,
   menutup sesi dan mengekspor laporan.

Preview kamera berbeda dari presensi: gunakan menu Preview Kamera untuk
diagnostik dan, bagi operator berwenang, preview identitas. Perilaku berbeda
menurut profil; lihat [panduan kamera](docs/camera-usage.md) dan
[Web Central](docs/ai-web-central.md).

## Dokumentasi

| Kebutuhan | Dokumen |
| --- | --- |
| Instalasi dan operasi | [Deployment](docs/deployment.md), [Windows](docs/windows-operator.md), [Web Central](docs/ai-web-central.md) |
| PC kamera lab | [Windows lab](docs/windows-lab-pilot.md), [AI Edge release gate](docs/ai-edge-release-gate.md) |
| Arsitektur | [Overview](docs/architecture/overview.md), [ADR](docs/adr/) |
| Kamera, model, kalibrasi | [Kamera](docs/camera-usage.md), [Model](docs/models.md), [Kiosk](docs/kiosk-realtime.md) |
| Keamanan dan privasi | [Security and privacy](docs/security-and-privacy.md) |
| Pengujian dan penerimaan | [Pengujian](docs/pengujian.md), [Backlog](docs/backlog.md) |
| Status pilot terbaru | [Audit operasional](docs/operations-status.md) |
| Akademik | [Sinkronisasi laporan capstone](docs/capstone-report-sync.md), [Proposal](docs/proposal/README.md) |

## Pengembangan dan pengujian

Ikuti [AGENTS.md](AGENTS.md). Setelah dependensi pengembangan terpasang,
jalankan `python3 scripts/check.py` (lint, typecheck, unit tests). CI
[Quality checks](.github/workflows/quality.yml) juga mencakup migrasi,
build dan pengujian integrasi/browser. Gunakan database terisolasi dan fixture
sintetis; jangan memasukkan data wajah siswa atau rahasia ke Git.

## Kesiapan operasional

Status sehat, model terpasang, dan tes sintetis lulus bukan bukti akurasi
biometrik nyata. Pilot aktif harus tetap diawasi, dengan persetujuan peserta,
fallback manual, kalibrasi dan uji fisik. Untuk rollout sekolah, selesaikan
penerimaan lapangan, backup/restore data berisi peserta dan pengelolaan kunci.
Lihat [status audit](docs/operations-status.md). Jangan menyalin rahasia atau
embedding ke log, screenshot, issue, atau dokumentasi.
