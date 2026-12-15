# Presensi Praktikum Face Recognition

Sistem presensi praktikum SMA berbasis kamera dengan keputusan kehadiran
terpusat, pengelolaan jadwal, enrollment, laporan, dan presensi manual.

## Pilih satu dari dua profil capstone

Gunakan **AI_EDGE** bila webcam terhubung ke PC lab yang menjalankan AI.
Pilih **AI_WEB_CENTRAL** bila kamera dibuka dari browser HP atau laptop dan
inferensi dijalankan di server privat. Tim melaporkan keduanya berfungsi
bersama mitra pada [laporan 11 Desember](docs/operations-status.md).
Lihat [audit performa dan batas bukti](docs/audit-capstone.md) sebelum
menetapkan kapasitas atau menyatakan target akurasi tercapai.

| Profil utama | Capture | Inferensi | Lingkungan uji |
| --- | --- | --- | --- |
| AI_EDGE (default) | Kamera PC lab | PC lab | Windows, Lenovo All-in-One Intel Core i3 dengan kamera bawaan |
| AI_WEB_CENTRAL | Kamera browser HP/laptop | Server privat | Ubuntu, home server Intel Core i5-10500, alokasi 4 CPU / 6 GiB |

Panduan: [Windows AI Edge](docs/windows-operator.md) dan
[AI Web Central](docs/ai-web-central.md). Pilih satu profil per instalasi;
keduanya memakai recognition-core dan Core API yang sama.

> **Di luar capstone** — AI_CENTRAL (gateway STB) tetap berupa konsep dengan
> implementasi parsial. Belum final, belum diuji di perangkat mitra dan
> tidak digunakan dalam capstone. Materi STB hanya untuk pengembangan.

## Arsitektur

```mermaid
flowchart LR
  E[AI_EDGE · webcam dan AI di PC lab] -->|Event pengenalan| C[Core API]
  B[AI_WEB_CENTRAL · kamera browser] -->|Burst JPEG| C
  C -->|Khusus Web Central| A[AI Service privat]
  A -->|Hasil inferensi| C
  C -->|Presensi tervalidasi| D[(PostgreSQL)]
  W[Dashboard Vue] --> C
```

Vue 3, Vite, TypeScript; FastAPI, SQLAlchemy, Alembic, PostgreSQL 16;
Python, OpenCV dan ONNX Runtime. Core memvalidasi sesi, snapshot roster,
otorisasi dan idempotensi sebelum mencatat presensi. Hasil inferensi bukan
catatan kehadiran. Preview identitas tidak mencatat presensi.

## Mulai dari clone GitHub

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
AI Web Central menggunakan Docker lokal. Launcher menyediakan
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

Ganti profil menjadi `edge` bila menggunakan AI Edge. Untuk Edge, jalankan juga agent native pada PC yang terhubung ke kamera. Pada Windows,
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
karakter). Setup ulang tidak mereset akun yang sudah ada. Untuk production,
buat akun awal secara interaktif melalui CLI
`presensi_api.auth.create_user` setelah migrasi dan seed role; lihat
[deployment](docs/deployment.md). Panduan [akun staf](docs/first-run-access.md)
menjelaskan akses development dan pengelolaan staf.

## Cara memastikan sistem siap

| Pemeriksaan | AI_EDGE | AI_WEB_CENTRAL |
| --- | --- | --- |
| Setelah startup | Perangkat online, kamera aktif, heartbeat baru dan konfigurasi diterapkan | AI privat siap dan capture diizinkan di Konfigurasi AI |
| Saat menguji kamera | Buka Preview Kamera di PC agent. Lanjutkan kamera bila dijeda | Izinkan kamera di HTTPS atau localhost. Uji kamera lokal hanya memeriksa gambar |
| Saat presensi | Pastikan sesi lab aktif dan roster termuat | Buka sesi, gunakan PIN lab di kiosk atau kamera dari detail sesi |
| Bukti berhasil | Periksa satu catatan untuk siswa di roster sesi | Periksa konfirmasi Core dan catatan yang sama di roster |

Docker saja tidak menjalankan agent webcam Edge. Jika kamera aktif tetapi
presensi belum muncul, periksa sesi, keanggotaan siswa saat sesi dibuka,
template dan konfigurasi pengenalan sebelum mengubah ambang.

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

Mulai dari [indeks dokumentasi](docs/README.md) untuk memilih panduan sesuai
peran dan profil.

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

AI Edge dan AI Web Central dinyatakan berfungsi pada pengujian lapangan
berdasarkan laporan tim (11 Desember 2026). Bukti penerimaan mitra berupa
lembar checklist dan dokumentasi kegiatan dikelola terpisah. Angka akurasi,
liveness dan latensi end-to-end belum dicantumkan tanpa catatan percobaan.
Load test dilaporkan berjalan baik oleh tim. Hasil uji lapangan berbeda dari
CI, health check dan tes sintetis. Gunakan fallback manual ketika verifikasi gagal.
Jadwal backup otomatis pilot kosong dinonaktifkan; kebutuhan pemulihan data
sekolah tetap harus dikelola sesuai kebijakan.
Lihat [status operasional](docs/operations-status.md) untuk rincian dan batas
verifikasi. Jangan menyalin rahasia atau embedding ke log, screenshot, issue,
atau dokumentasi.
