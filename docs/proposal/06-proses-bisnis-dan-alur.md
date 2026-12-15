# 06 — Proses Bisnis dan Alur Keseluruhan

Konsisten dengan [03](03-fitur-dan-peran.md) (F-03, F-05, F-06, F-12),
[04](04-use-case.md) (UC4, UC6, UC7), [05](05-activity.md) (§5.3, §5.5, §5.6),
dan [08](08-arsitektur.md) (satu core, pipeline, keamanan data wajah).
Otoritas attendance tunggal selalu Core API untuk AI_EDGE maupun AI_WEB_CENTRAL:
AI service dan edge agent tidak pernah menulis `attendance_records`.

## 6.1 Alur presensi capstone

```mermaid
flowchart TD
  A[Guru membuka sesi] --> B[Core menyimpan snapshot roster]
  B --> C{Profil instalasi}
  C -->|AI_EDGE| D[Agent memuat galeri dan memproses kamera lokal]
  C -->|AI_WEB_CENTRAL| E[Browser berizin mengirim burst melalui Core ke AI privat]
  D --> F{Core memvalidasi hasil dan sesi}
  E --> F
  F -->|Sah dan baru| G[Catat presensi]
  F -->|Sudah tercatat| H[Tampilkan status yang ada]
  F -->|Ambigu atau gagal| I[Ulangi atau minta bantuan petugas]
  G --> J[Guru meninjau roster dan menutup sesi]
  H --> J
  I --> J
```

## 6.2 Sequence sesi dan presensi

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

## 6.3 Sequence enrollment

```mermaid
sequenceDiagram
  participant Op as Laboran
  participant Web as Vue SPA
  participant API as Core API
  participant DB as PostgreSQL
  Op->>Web: Pilih siswa + capture 3-10 frame
  Web->>API: POST /enrollments/captures/review (tanpa simpan)
  API->>API: Validasi kualitas dan periksa kemiripan
  API-->>Web: Bukti review + peringatan umum
  Op->>Web: Konfirmasi simpan secara eksplisit
  Web->>API: POST /enrollments/captures/confirm (bukti dan frame sama)
  API->>DB: Validasi ulang; simpan maks 5 template terenkripsi + versi model
  Note over API: Bytes gambar dibuang setelah request; tanpa kolom image di DB
  API-->>Web: Status enrolled + audit
```

Aturan: minimal 3 capture lolos agar batch diterima; tiap capture maksimal
3 MB dan total maksimal 15 MB; template aktif yang sudah ada harus di-revoke
per batch sebelum re-enroll. Tanpa data wajah siswa nyata/minor di
repo/cloud/CI — fixture hanya sintetis/publik legal/relawan dewasa bersedia.

## 6.4 State machine sesi (render → "State Diagram Sesi")

```mermaid
stateDiagram-v2
  [*] --> eligible : jadwal eligible hari ini
  eligible --> active : manual-open di dalam jendela / auto-open worker 10 dtk
  eligible --> manual_override : manual-open di luar jendela
  active --> closed : akhir jadwal (worker 10 dtk) / tutup manual
  manual_override --> closed : akhir jadwal (worker 10 dtk) / tutup manual
  active --> active : sesi kedua jadwal sama ditolak 409
  manual_override --> manual_override : sesi kedua jadwal sama ditolak 409
  closed --> [*]
  note right of closed : cancelled dicadangkan di skema, belum ada endpoint penulisnya
```

Auto-open worker berjalan tiap 10 detik untuk guru bermode `automatic` dan
melewati roster kosong (tidak ada sesi dibuat bila snapshot roster kosong).
`mode` di policy hanya default administratif; worker memakai
`users.opening_mode` tiap guru, dan manual-open tidak digate `mode` policy.
Manual-open di dalam jendela otomatis → `active`; di luar jendela →
`manual_override`. Sesi kedua untuk jadwal yang sama selama masih berjalan
ditolak 409. Tutup sesi hanya menuju `closed`, otomatis di akhir jadwal
atau manual oleh pemegang `SESSION_OPERATE`.

## 6.5 State machine track wajah (inti fail-closed)

```mermaid
stateDiagram-v2
  [*] --> collecting : track baru / reset
  collecting --> collecting : awaiting_consensus / sampling_skipped
  collecting --> retry_frontal : ambigu / margin kecil / single-identity / quality gagal
  collecting --> rejected : top1_below_threshold / spoof
  retry_frontal --> collecting : frontal look diulang
  rejected --> [*]
  collecting --> accepted : N frame sepakat + threshold lolos
  accepted --> [*] : kirim event matched
  note right of retry_frontal : status NEED_FRONTAL_RETRY adalah arahan frontal look, tidak pernah auto-accept
```

State domain `retry_frontal` diekspos sebagai status mesin
`NEED_FRONTAL_RETRY`: fallback frontal look, bukan auto-accept. Hanya state
`accepted` yang boleh mengirim event `matched`; walk-through adalah fast path,
frontal look adalah fallback.

Reason code yang dilaporkan, dikelompokkan sesuai kode:
deteksi `no_face` / `multiple_faces`; quality
`face_crop_empty`, `quality_unavailable`, `face_too_small`,
`frame_blurry`, `lighting_out_of_range` (fallback `quality_rejected`);
liveness `liveness_disabled`, `liveness_score_missing`,
`liveness_below_threshold`, `liveness_rejected`,
`liveness_inconclusive` (+ reason model bila ada); temporal/match
`no_candidate`, `single_identity_gallery`, `top1_below_threshold`,
`top1_top2_margin_too_small`, `awaiting_consensus`, `sampling_skipped`.

## 6.6 Tabel keputusan event → record (untuk Bab "aturan bisnis")

| Kondisi | Hasil |
|---|---|
| Sesi/device tidak ditemukan (404 `session_not_found` / `device_not_found`) | Tanpa event tersimpan; buka sesi atau daftarkan device dulu |
| matched + fingerprint sama (replay idempoten) | Kembalikan hasil tersimpan (`replayed: true`) |
| event_id sama + isi beda | 409 `event_id_reused`; tanpa record baru |
| matched + 10 reason resmi di bawah | Event audit tersimpan + reason, tanpa record |
| matched + rantai validasi lolos | `present` (dalam grace) / `late` (lewat grace) |
| ambiguous / no_match / error | Event audit saja, tanpa record; UI: `retry_frontal` untuk ambigu |

Sepuluh reason resmi `attendance_decision` (urutan evaluasi sama dengan kode:
akses dulu, lalu device/sesi/roster/match/duplikat): `session_not_accessible`,
`device_inactive`, `device_camera_disabled`, `device_laboratory_mismatch`,
`session_inactive`, `student_not_found`, `student_not_in_session_roster`,
`recognition_not_matched`, `liveness_failed`, `attendance_already_recorded`.

## 6.7 Jaminan lintas alur

Urutan stage pipeline inti (tiap stage diukur waktunya via
`timing_observer`): `temporal_sampling → preprocess → detect → quality →
align → liveness → embed → match → temporal_decision`. Fail-closed:
threshold identitas wajib kalibrasi lokal (tanpa default internet; service
menolak start tanpa threshold), liveness required yang gagal menghentikan
embed/match, dan custom engine yang accept saat PAD gagal dipaksa
`retry_frontal`/`rejected`.

AI service menarik managed config dari Core API memakai sync token
(polling berversi dengan proteksi rollback); Core tidak pernah mendorong
config. Edge device memakai pola tarik yang sama untuk runtime
configuration. Diagram di dokumen ini tanpa secret, token, URL internal,
atau data biometrik — konsisten dengan kebijakan tanpa image mentah dan
tanpa embedding di log/queue/respons.
