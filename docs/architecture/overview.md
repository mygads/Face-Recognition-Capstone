# Arsitektur Presensi Face Recognition

Capstone memakai satu aplikasi Vue, Core API FastAPI, PostgreSQL dan
`libs/recognition-core`. Pilih satu jalur per instalasi.

- **AI_EDGE** menjalankan inferensi pada PC lab dan mengirim event ke Core.
- **AI_WEB_CENTRAL** mengirim burst dari browser melalui Core ke AI privat.

Core memeriksa otorisasi, sesi, snapshot roster dan duplikasi. Hasil ambigu
memerlukan percobaan ulang atau penanganan manual. Event pengenalan dan
catatan kehadiran disimpan terpisah. Preview tidak mencatat presensi.

Rujukan desain meliputi [core bersama](../adr/ADR-001-shared-recognition-core.md),
[preview](../adr/ADR-002-session-opening-and-camera-preview-safety.md),
[pembukaan sesi](../adr/ADR-003-per-teacher-opening-mode-and-manual-override.md)
dan [kamera browser](../adr/ADR-004-browser-only-central-proposal.md).

## Matriks deployment

| Bentuk | Profile recognition | Di server | Di kamera |
| --- | --- | --- | --- |
| VPS + PC edge lab | AI_EDGE | PostgreSQL, Core API, Vue statis/reverse proxy | Native AI_EDGE edge-agent + YuNet/SFace per PC Ubuntu |
| Browser guru/laboran | AI_WEB_CENTRAL | PostgreSQL, Core, Vue, AI Service privat | Browser HTTPS/localhost; tanpa agent |
| Satu komputer | AI_EDGE | Compose lokal + web | Native edge-agent membuka webcam komputer yang sama |

Single-computer adalah topologi development/demo, bukan profil recognition tambahan. Untuk development, Docker menampung
PostgreSQL/Core API, Vite native untuk HMR, edge-agent/webcam native. Target
deployment PC edge dan semua server pusat: Ubuntu. Windows hanya untuk
development lokal dan demo supervised. Detail runbook: [deployment](../deployment.md).

## Profile A — AI_EDGE

Setiap lab menghubungkan kamera UVC ke PC edge. Agent menjalankan pipeline
`recognition-core` lokal, memakai gallery sesi aktif yang dicache, lalu mengirim
recognition event ke Core API dengan UUID idempotency (`event_id`) agar retry
jaringan aman. Saat API putus sementara, event antre di SQLite outbox; gallery
memory kedaluwarsa dan agent fail-closed sampai cache segar tiba.

```mermaid
flowchart LR
  Camera[Webcam lab] --> Agent[Edge Agent di PC]
  Agent --> Core[libs/recognition-core]
  Agent -->|recognition event / retry queue| API[FastAPI Core API]
  Web[Vue SPA] --> API
  API --> DB[(PostgreSQL)]
```

## Profil B — AI_WEB_CENTRAL

Browser operator terautentikasi atau kiosk dengan grant PIN lab membuka lease pada sesi aktif dan mengirim burst
JPEG biner ke Core. Core memvalidasi permission, scope, lease dan revision
snapshot roster. AI Service privat menjalankan recognition-core dengan
worker pool dan cache galeri terbatas. Core melakukan pemeriksaan ulang sebelum
commit idempoten dan mengembalikan receipt, termasuk presensi yang sudah tercatat.
Tidak ada template atau token perangkat yang diberikan ke browser. Uji kamera
lokal tidak membuat lease, upload, recognition event, atau attendance record.
Preview identitas berizin terpisah dari presensi, tanpa sesi aktif. Kiosk yang
gagal verifikasi menyediakan percobaan ulang untuk peserta yang sama.
Profil ini sudah diimplementasikan sebagai guarded pilot; akurasi dan
persetujuan biometrik operasional masih terpisah. Lihat [panduan](../ai-web-central.md).

## Batas domain dan aliran data

- Matching dibatasi snapshot roster sesi aktif bila memungkinkan; threshold
  dikalibrasi dari data uji lokal (tanpa default internet).
- Sebelum/sesudah sesi pada AI_EDGE, preview boleh memakai gallery sementara
  yang dibatasi siswa bertemplate di kelas dengan jadwal valid hari itu di lab
  tersebut. Gallery ini hanya di memory, masa cache dibatasi, tidak pernah
  membuat event/record. Saat sesi aktif, agent wajib kembali ke snapshot roster.
- Recognition memakai bukti multi-frame dan margin Top-1/Top-2. Ambigu → retry
  frontal, bukan presensi final.
- Frame mentah diproses sementara, tidak disimpan default. Embedding template
  disimpan sebagai ciphertext AES-256-GCM. Log dan respons operator bebas
  gambar, embedding, token, password, dan secret.
- Template wajah menyimpan nama dan versi model. Pilihan model butuh tinjauan
  lisensi dan validasi lokal. Data siswa nyata/minor tidak dipakai di
  cloud/CI dan tidak masuk repository.

## Preview kamera pra-sesi (15 menit)

Preview lokal operator terautentikasi (ADMIN/LABORANT) menampilkan kotak wajah
dari pemeriksa kualitas kamera dan kandidat nama/kelas. Bila tidak ada sesi
aktif, gallery hanya mencakup kelas yang dijadwalkan di lab itu hari tersebut,
dalam jendela mulai **15 menit sebelum jadwal sampai akhir jadwal**. Nama
ditandai kandidat; cosine adalah skor kecocokan, bukan probabilitas. Jalur
preview tidak pernah membuat recognition event atau attendance record. Saat
sesi aktif, hanya snapshot roster sesi yang dipakai.

## Peta repository

| Path | Isi |
| --- | --- |
| `apps/web` | Vue UI; type client dari OpenAPI |
| `apps/api` | HTTP schema/router, permission, service SQLAlchemy, config migrasi |
| `apps/edge-agent` | Capture UVC native, runtime AI_EDGE dan STB_GATEWAY |
| `apps/ai-service` | Inference frame terpusat |
| `libs/recognition-core` | Protokol domain, pipeline, temporal decision |
| `infra/deployment` | Compose production dan bootstrap DB |
| `infra/docker` | Image service |
| `scripts` | Task runner dev/check/regression; `start-local.py` entry point |
| `docs/architecture` | Kontrak sistem dan keputusan fitur |
| `tests` | Harness regresi sintetis, AI/deployment benchmark |

## Mulai lokal

```powershell
# Windows
py -3 scripts/start-local.py
# Ubuntu
python3 scripts/start-local.py
```

Perintah ini membuat `.env` lokal, menjalankan PostgreSQL/Core API, migrasi
Alembic + seed role, bootstrap admin, memasang dependency web, dan menjalankan
Vite pada loopback. Untuk Edge, jalankan agent pada host webcam. Untuk Web
Central, tambahkan `--profile web-central` dan ikuti [panduan aktivasi](../ai-web-central.md).
Lihat [akses awal](../first-run-access.md) untuk akun baru. Bootstrap tidak
mengatur ulang akun lama.

## Alur enrollment dan session-to-attendance

```mermaid
sequenceDiagram
  participant Teacher
  participant Web as Vue
  participant API as Core API
  participant DB as PostgreSQL
  participant Device as Agent PC lab
  participant AI as AI Service privat
  Teacher->>Web: Buka sesi terjadwal
  Web->>API: Buka sesi
  API->>DB: Simpan sesi dan snapshot roster
  alt AI_EDGE
    Device->>API: Minta galeri sesi dengan kredensial perangkat
    API-->>Device: Galeri terbatas dan masa berlaku
    Device->>Device: Inferensi lokal
    Device->>API: Event pengenalan dengan event_id
  else AI_WEB_CENTRAL
    Web->>API: Minta izin capture sementara
    API-->>Web: Lease sesi
    Web->>API: Burst JPEG dan ID percobaan
    API->>AI: Inferensi dengan galeri sesuai revisi
    AI-->>API: Hasil verifikasi
  end
  API->>DB: Validasi dan catat hanya jika sah dan belum tercatat
  Web->>API: Periksa roster
  API-->>Web: Status kehadiran terbaru
```

Enrollment: operator ADMIN/LABORANT memilih kelas + siswa, capture 4 frame
setelah countdown 3 detik, API memproses YuNet/SFace, menolak frame
buruk/multi-wajah. Review tidak menyimpan atau mengaktifkan acuan wajah;
setelah konfirmasi eksplisit, API menyimpan 3–5 embedding terbaik terenkripsi
AES-256-GCM. Raw capture dibuang. Revokasi menghapus SEMUA template aktif
siswa sekaligus.

## Baseline UI

`apps/web` satu-satunya frontend: Vue 3 + Vite + TypeScript. Baseline visual
Gentelella v4.1.1 dipakai sebagai design token (SCSS, layout, ikon, pola
komponen); perilaku UI dibangun sebagai komponen Vue — jangan menjalankan
script vanilla template yang memutasi DOM milik Vue. Router memakai dua branch
layout: `/auth` (login) dan `/app` (area terautentikasi). Tema tersimpan
sebagai `presensi.theme` di local storage, fallback ke preferensi OS. Menu
sidebar hanya memuat rute yang sudah diimplementasikan; atribusi dan lisensi
MIT Gentelella dipertahankan (lihat `docs/licenses/`).

Branding sekolah (reskin 2026-11-10, sumber Figma UI CAPSTONE node 47-1082):
logo `apps/web/public/logo-sekolah.png` (180px; tampil 40px sidebar, 96px
login, 48px kiosk) dipakai di sidebar, halaman login, dan layar kiosk publik;
palet navy `#102A43` (sidebar/header/primer) + aksen emas `#D4A72C` + kanvas
`#F8FAFC` sebagai token `--st-*` di `stitch-tokens.css` (`--st-gold*` tambahan;
prefix `--st` agar tidak menabrak Gentelella); `theme-color` + favicon navy di
`index.html`; font `Inter` + ikon `Material Symbols Outlined`.

## Status implementasi

| Area | Status |
| --- | --- |
| Master data, roster, jadwal, sesi, import, device registry, report | Tersedia; lihat sisa tugas di backlog |
| Enrollment, template terenkripsi, revoke/re-enroll | Tersedia |
| AI_EDGE dan AI_WEB_CENTRAL | Berfungsi menurut [laporan tim](../operations-status.md) |
| Presensi manual guru, opening_mode per guru, manual_override | Tersedia |
| Validasi kuantitatif akurasi dan latensi di perangkat sasaran | Bukti belum lengkap — `MANUAL HARDWARE TEST REQUIRED` |

Tabel sisa tugas dan riwayat: [backlog](../backlog.md). Detail tiap subsistem:
[fondasi backend](fondasi-backend.md), [siklus presensi](siklus-presensi.md),
[AI inferensi](ai-inferensi.md), [perangkat dan konfigurasi](perangkat-dan-konfigurasi.md).


## Pemisahan preview identitas dan keputusan presensi (AI_EDGE)

Kamera fisik tetap dimiliki satu agent. Preview operator menggunakan frame
yang sama, worker diagnostik tersendiri, recognizer terkalibrasi terpisah,
dan galeri memory-only dari seluruh siswa aktif dengan template aktif pada
kelas aktif. Endpoint /devices/{device_id}/identity-preview-gallery memerlukan
kredensial kamera dan token operator ADMIN atau LABORANT yang ditugaskan pada
lab tersebut. Galeri berlaku maksimum 30 detik; lease identitas maksimum
45 detik dan pembaruan memerlukan otorisasi Core lagi. Token operator tidak
disimpan ke disk. Kandidat disembunyikan saat frame tidak segar, tidak jelas,
atau mode uji aktif. Galeri ini tidak diteruskan ke pipeline presensi.

Pipeline presensi tetap memakai snapshot roster sesi aktif dan validasi
Core, terlepas dari apakah halaman preview identitas terbuka. Mode Uji kamera
dan kalibrasi tetap merupakan diagnostik terpisah; jangan gunakan mode uji
ketika presensi otomatis sedang berlangsung. AI_CENTRAL belum mendapat
preview identitas lintas kelas ini.

Kiosk yang berpasangan menerima satu kartu sementara dari Core melalui SSE
atau polling, hanya untuk event kamera yang sesuai. Kartu pertama dan kartu
deteksi kembali memakai nama/NIS snapshot, waktu presensi asli, serta status
catatan awal. Tidak ada perubahan skema tabel atau aturan idempotency.

## Lampiran konsep AI_CENTRAL

Gateway STB belum final, belum diuji pada perangkat mitra dan tidak digunakan dalam capstone.

STB ARM64 menjalankan agent ringan tanpa model recognition lokal: capture UVC
640×360 pada 10 FPS (batas runtime 1280×720/15 FPS), motion/quality gate,
cooldown, lalu burst maksimal 5 JPEG melalui LAN tepercaya ke AI service pusat.
AI service mengambil gallery sesi aktif dari Core API dengan kredensial
perangkat, menjalankan `recognition-core` yang sama, mengembalikan keputusan
terbatas ke gateway untuk dikirim sebagai event ke Core API. Frame transient,
tidak disimpan default. Gallery AI Central hanya di memory dengan expiry.

```mermaid
flowchart LR
  Camera[Webcam lab] --> STB[Edge Agent di STB]
  STB -->|frame burst via LAN| AI[Central AI Service]
  AI --> Core[libs/recognition-core]
  AI -->|hasil recognition| STB
  STB -->|recognition event| API[FastAPI Core API]
  Web[Vue SPA] --> API
  API --> DB[(PostgreSQL)]
```
