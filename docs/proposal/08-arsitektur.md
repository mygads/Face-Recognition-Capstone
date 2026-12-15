# 08 — Arsitektur Detail

Sumber: `docs/architecture/*`, `docs/adr/*`, `libs/recognition-core`,
`apps/edge-agent`, `apps/ai-service`, `apps/api`.

Stack terverifikasi: Vue 3 + Vite + TypeScript, FastAPI, PostgreSQL
(+ pgvector opsional untuk embedding), Python + OpenCV + ONNX Runtime
melalui `libs/recognition-core`. Diagram menunjukkan jalur data untuk masing-masing instalasi.

## 8.1 Komponen sistem

```mermaid
flowchart LR
  E[AI_EDGE · webcam dan AI di PC lab] -->|Event pengenalan| C[Core API]
  B[AI_WEB_CENTRAL · kamera browser] -->|Burst JPEG| C
  C -->|Khusus Web Central| A[AI Service privat]
  A -->|Hasil inferensi| C
  C -->|Presensi tervalidasi| D[(PostgreSQL)]
  W[Dashboard Vue] --> C
```

## 8.2 Dua profil, satu core

| Aspek | AI_EDGE | AI_WEB_CENTRAL |
| --- | --- | --- |
| Kamera | Agent native PC lab | Browser petugas atau kiosk |
| Inferensi | PC lab dengan galeri sesi | AI Service privat dengan cache per revisi |
| Jaringan | Event dengan UUID dan antrean lokal | Burst melalui Core dan hasil per percobaan |
| Ketika gagal | Periksa status agent dan masa berlaku galeri | Periksa izin, koneksi dan ketersediaan AI |

Kedua profil menggunakan aturan presensi Core. Lihat [alur sesi](06-proses-bisnis-dan-alur.md)
dan [ADR kamera browser](../adr/ADR-004-browser-only-central-proposal.md).

## 8.3 Pipeline recognition-core (urutan stage + waktu per stage)

`temporal_sampling → preprocess → detect → quality → align → liveness →
embed → match → temporal_decision`. Setiap stage diukur waktunya
(`timing_observer`; header `X-Recognition-Stage-Timings-Ms` bila benchmark on).

| Stage | Model/aturan terverifikasi |
|---|---|
| detect | YuNet (`opencv-zoo-yunet`); ≠1 wajah → `no_face`/`multiple_faces`, tanpa embed/match |
| quality | `min_face_pixels` 80, laplacian ≥45, brightness 25–235; gagal → reset evidence + retry |
| align + embed | SFace (`opencv-zoo-sface`); model name/version wajib cocok, beda → `ValueError` |
| match | Cosine; matcher TANPA threshold default (fail-closed); tie-break by student_id |
| liveness | Opsional; AntiSpoof MN3 (ONNX). Bila required dan gagal → tidak ada embed sama sekali; custom engine yang accept saat PAD gagal dipaksa `retry_frontal`/`rejected` |
| temporal | `minimum_agreeing_frames` 3, `best_frame_count` 5, `max_history_frames` 10; Top-1 ganti → evidence dibuang; gallery 1 identitas → `single_identity_gallery` (retry, bukan accept) |

Default AI Central (terverifikasi `config.py`): sample tiap 1 frame, agreeing 3,
best 5, history 10, burst ≤5, frame ≤3 MiB, request ≤20 MiB, timeout 5 dtk,
rate 10/dtk (burst 20), gallery TTL 300 dtk, token device ≥32 char ASCII.
Threshold Top-1/margin default KOSONG = service degraded, bukan angka tebak.

## 8.4 Keamanan data wajah

1. Raw image transient di memori; tidak ada kolom image/embedding di outbox,
   log, queue, respons (allowlist outbox 13 field skalar).
2. Embedding AES-256-GCM (`embedding_ciphertext` + `encryption_key_id`);
   revoke = soft-delete + ciphertext tidak lagi dibutuhkan. Rotasi kunci via
   CLI `biometric_key_rotation` (re-enkripsi batch 100 ke kunci aktif).
3. Template menyimpan `model_name` + `model_version`; galeri menolak versi beda.
4. Batas API: device 120/mnt, enrollment 10/mnt, body 16 MiB, CORS ketat.
5. Tanpa data wajah siswa nyata/minor di repo/cloud/CI; fixture = sintetis /
   publik legal / relawan dewasa bersedia.
6. Retensi: `PRESENSI_RECOGNITION_EVENT_RETENTION_DAYS` (default 90 hari,
   rentang 1–3650) batch 500 berdasar `created_at` — event bertaut record
   di-redacted (bukan dihapus), event tanpa record dihapus; sweep retensi
   beraudit dengan aktor sistem null.

## 8.5 Keputusan arsitektur (ringkas)

- **ADR-001**: satu `recognition-core` untuk edge + central (reuse, bukan fork).
- **ADR-002**: mode pembukaan sesi + preview pra-sesi aman (tanpa event).
- **ADR-003**: `opening_mode` per guru + `manual_override` + auto-close selalu
  — status implementasi **Selesai** (migrasi `f4e5d6c7b8a9`).

## 8.6 Batas hardware (`MANUAL HARDWARE TEST REQUIRED`)

Belum boleh diklaim sebelum uji hardware target: nilai threshold terkalibrasi,
latency p50/p95 per profil, throughput, walk-through vs frontal di 2 ruang
paralel, dan perbandingan AI_EDGE vs AI_WEB_CENTRAL (harness `tests/ai-benchmark`,
protokol `docs/pengujian.md`, deployment-benchmark).

## 8.7 Komunikasi agent dan preview khusus AI_EDGE

```mermaid
sequenceDiagram
  participant PC as Edge PC
  participant API as Core API FastAPI
  participant WEB as Vue SPA (browser lab)
  PC->>API: POST device-heartbeat (camera_metrics)
  PC->>API: GET active-sessions (discovery)
  PC->>API: GET active-session-cache / preview-gallery
  PC->>API: GET runtime-configuration + POST status
  Note over API: Kesiapan agent dipantau melalui heartbeat
  WEB->>PC: Preview loopback http://127.0.0.1:8765 (khusus AI_EDGE)
```

1. `recognition_events` adalah bukti audit yang SELALU disimpan
   (`decide_recognition_event`: event ditulis dulu, lalu validasi).
   `attendance_records` HANYA lahir bila 5 syarat lolos (device aktif dan
   lab sama, sesi aktif, kandidat di snapshot roster, outcome matched +
   liveness lolos, belum ada record student+sesi); duplikat dan replay
   idempoten tidak membuat record baru.
2. Preview pra-sesi khusus AI_EDGE: browser hanya dari `localhost`/
   `127.0.0.1` ke `http://<host>:8765` (agent bind loopback-only);
   operator `ADMIN`/`LABORANT` via `POST /v1/session`, token preview
   300 detik untuk `GET /v1/status` + `GET /v1/frame.jpg`.
3. Gallery preview (`GET preview-gallery`) hanya untuk profil AI_EDGE
   (409 bila profil lain), ditolak 409 bila ada sesi aktif, dan dibatasi
   jadwal lab hari ini: `mulai−15 menit ≤ sekarang < selesai`; 404 bila
   tidak ada kelas terjadwal. Kandidat diagnostik bersifat transient
   (kedaluwarsa ±3 detik), tidak mengirim event, tidak membuat record.
   Event presensi hanya dikirim saat sesi aktif dan track `accepted`.
4. Threshold identitas (`min_top1_similarity`, `min_top1_top2_margin`)
   wajib kalibrasi lokal; kosong = service degraded, bukan angka tebak.
   Nilai hardware-only pada dokumen ini bertanda
   `MANUAL HARDWARE TEST REQUIRED`.
