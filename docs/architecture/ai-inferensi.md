# AI Inferensi: recognition-core, AI Service, Edge/STB Agent

> Capstone hanya menggunakan AI_EDGE dan AI_WEB_CENTRAL. AI_CENTRAL (STB)
> merupakan konsep yang belum final dan belum diuji pada perangkat mitra.
> Lihat [status penerimaan](../operations-status.md).

Satu pipeline Python di `libs/recognition-core` dipakai ulang oleh AI_EDGE,
AI_CENTRAL dan AI_WEB_CENTRAL.
Tanpa FastAPI di core. Threshold identitas tidak punya default produksi — wajib
kalibrasi lokal (lihat [pengujian](../pengujian.md) dan
[models](../models.md)). Jangan salin threshold dari internet sebagai nilai
final.

## recognition-core: pipeline dan stages

Urutan `RecognitionPipeline`: preprocess → detect → quality assessment →
alignment → liveness → embedding → gallery matching → temporal decision. Frame
tidak aman/tidak cukup berhenti sebelum stage mahal/sensitif. Temporal decision
memiliki tracking window, threshold match, ambiguity policy, dan frontal retry;
`MultiFrameDecisionEngine` implementasi lokalnya: sampling sebelum inference,
agregat frame kualitas-terbaik per track ID stabil, reset evidence saat
identitas pemenang berganti atau kualitas tak acceptable. Butuh N frame sepakat
terkonfigurasi; tiap evidence frame dan rata-rata frame terpilih harus lolos
cosine Top-1 dan margin Top-1−Top-2. Tiap burst central memakai track id baru sehingga konsensus wajib tercapai dalam SATU burst: `ceil(max_frames_per_burst/sample_every)` wajib menutupi `minimum_agreeing_frames` — kombinasi tak-tercapai ditolak saat startup AI service (bukan macet diam di "collecting"); sisi edge kontinu memakai rumus `ceil(ttl×fps/stride) >= minimum`, ditolak startup dan managed-config bila melanggar. Detail knob: [benchmark README](../../tests/ai-benchmark/README.md#menerapkan-hasil-kalibrasi-lokal--env-produksi).

Margin ambigu → state domain `retry_frontal` / `NEED_FRONTAL_RETRY`, tidak
pernah auto-accept. Kandidat satu identitas distinct
(`single_identity_gallery`) juga non-accepting: tanpa runner-up, margin Top-1/
Top-2 undefined sehingga similarity saja tidak bisa accept. Pipeline re-query
matcher dengan limit lebih lebar bila truncasi menyembunyikan runner-up (satu
siswa punya beberapa template dalam `max_candidates` ketat); temporal engine
tetap otoritatif atas accept/reject pada set lebar. Gallery satu identitas
genuin tetap fail-closed — guru menutup via presensi manual.

Liveness eksplisit di `RecognitionPipeline`: disabled = skip anti-spoof;
enabled butuh model + cutoff `min_live_score` terkalibrasi. Skor non-finite (NaN/±inf) dari model liveness dipetakan ke None (observasional) agar event matched tetap tercatat, bukan hilang karena validasi outbox. Required=True
memblokir accept saat skor missing/inconclusive/gagal (plus guard fail-closed
kedua terhadap custom temporal engine); optional = observasional. Kandidat
`anti-spoof-mn3` (ONNX Runtime) hanya evaluasi: lisensi/training-dataset
(CelebA-Spoof, non-commercial research) belum cleared untuk operasional —
repo tanpa weights, tanpa download. Pada profil native, produksi tanpa liveness cleared wajib
kontrol fisik/sesi terdokumentasi. AI_WEB_CENTRAL selalu mensyaratkan liveness
aktif dan wajib; ketersediaan model bukan bukti efektivitasnya.

Kontrak stage = protokol Python (FaceDetection, FaceQuality, FaceEmbedding,
CandidateMatch, RecognitionDecision, TrackDecision); adapter OpenCV/ONNX bisa
diganti. Install default tanpa runtime eksternal; extra `opencv` untuk
YuNet/SFace. Path model dari konfigurasi deployment; tidak ada download saat
runtime. `FaceEmbedding` menyimpan model name/version + vector; core tidak
persist vector. Cosine [-1, 1]; confidence/quality [0, 1]; margin ternormalisasi
[0, 1]. Fake stages deterministik di `recognition_core.testing` hanya untuk
unit test framework-free; adapter produksi dilarang import fake tersebut.
Matcher cosine tanpa threshold default; kebijakan temporal/bisnis memakai
threshold hasil evaluasi lokal. Margin ternormalisasi [0, 1] di core; parser
burst central menerima [0, 2] (raw gap) dan gateway meng-clamp ke [0, 1] agar
lolos CHECK DB tanpa membuang sinyal — bukan drop ke null. `RecognitionRunner`
mengingat maksimal 1024 track id per sesi (evict tertua) sebagai bookkeeping
reset; engine temporal tetap evict via TTL.

## ai-service (AI_CENTRAL)

Host inference pusat, bukan API bisnis kedua. STB/edge tepercaya mengirim burst
kronologis via LAN privat; service verifikasi UUID + bearer device, rate/body
limit, decode aman bounded-memory (hanya JPEG/PNG/WebP), lalu menjalankan
recognition-core. Auth fail-closed: tanpa `device_tokens` terkonfigurasi →
`503 auth_misconfigured` + startup warning. Open auth hanya opt-in eksplisit
saat gallery validation didelegasikan ke `CoreApiGalleryProvider` (mode Core
API), bukan registry lokal. Respons: track state/outcome, kandidat UUID,
confidence, reason code, observation count, model version, skor liveness
opsional — tanpa frame/embedding.

```mermaid
sequenceDiagram
  participant Edge as Trusted edge device
  participant AI as Central AI service
  participant Core as recognition-core
  participant API as Core API
  Edge->>AI: Bearer + device UUID + frame burst
  AI->>AI: Size/rate/auth; decode aman
  AI->>Core: Frame + gallery sesi aktif
  Core-->>AI: Track decision + kandidat
  AI-->>Edge: Decision saja
  Edge->>API: Recognition event idempoten
  API->>API: Validasi sesi/roster/duplikat/grace
```

`SessionGalleryCache`: memory-only, key `(device_id, session_id)`, hanya
snapshot aktif timezone-aware; expiry = min(server expiry, akhir sesi,
`max_age`); invalidate per device / expire / restart (temporal track ikut
dibersihkan). `CoreApiGalleryProvider` mengambil gallery via device runtime
Core API (decrypt template sesuai scope device/lab/sesi/model); cache memory
bertahan saat Core API outage sampai expiry; restart butuh Core API lagi.
Tidak ada route upload gallery publik.

Konfigurasi: file model YuNet/SFace lokal provisioned (startup tidak pernah
download; command setup eksplisit bisa mengunduh pinned). Quality/recognition
policy (termasuk threshold terkalibrasi) diterbitkan admin di **AI & kamera**;
AI Central poll Core API via `PRESENSI_AI_CONFIG_SYNC_TOKEN`, validasi
allowlist, rebuild runner, laporkan revisi di `/health`. Tanpa runner valid
→ degraded, tanpa recognition. Outage Core API sementara → policy terakhir
tetap dipakai, sync dilaporkan unavailable; threshold kosong → tetap degraded (tidak fallback ke nilai tebak). Kegagalan apply yang valid-skema tapi ditolak worker central diteruskan sebagai `central_ai_config_sync_error_code` di `GET ai-readiness` agar panel AI & kamera menampilkan sebab, bukan sekadar revisi beda.
(tidak fallback ke nilai tebak). `/health` = process check; `/metrics` =
bounded count + p50/p95 latency burst (agregat, tanpa label student/device;
akses dibatasi jaringan operasi). Liveness default disabled.

## AI Web Central (kamera browser)

Core menerima capture biner dari browser berizin, memvalidasi lease dan roster,
lalu menghubungi AI Service privat. Worker pool melakukan inference dan
mengembalikan keputusan kepada Core; tidak membuat attendance record sendiri.
Untuk profil web, AI menghitung ulang bukaan kedua mata pada gambar pertama,
kedua dan terakhir dengan model landmark lokal. Ketiganya harus lolos
pemeriksaan kualitas, keaslian dan kecocokan pada subjek yang sama.
Satu gambar buram di antara kedipan dan gambar terakhir boleh dilewati
tanpa menyumbang suara. Wajah berganti, keaslian gagal atau hasil ambigu
menggagalkan verifikasi. Bukti kedip tidak dibawa ke percobaan berikutnya.
Preview identitas berizin tidak membuat catatan presensi. Monitoring agregat
membedakan kualitas capture, liveness, matching, consensus dan alasan lain.
Lihat [panduan Web Central](../ai-web-central.md) untuk kontrak, alur kiosk
dan pemeliharaan.

## edge-agent / STB gateway

Dua mode runtime via `mode` di YAML. `AI_EDGE` inference lokal; `STB_GATEWAY`
jalur ringan ARM64 tanpa import/instansiasi pipeline recognition.

STB: satu device UVC mode V4L2 (contoh 640×360@10 FPS; tolak runtime di atas
1280×720/15 FPS), gate murah (frame-difference grayscale 160×90, brightness,
Laplacian-variance) + periodic sampling fallback, cooldown, encode maks 5 JPEG
quality-passing in-memory → POST ke burst endpoint AI Central terautentikasi.
Tanpa tulis disk; respons service tanpa image/embedding. Discovery sesi aktif
via Core API per lab device; tolak discovery ambigu (>1 sesi aktif). Deadline
offline lokal = min(cache API, akhir sesi jadwal). Keputusan AI diteruskan ke
Core API sebagai recognition-event allowlisted; hanya payload itu masuk outbox
SQLite FIFO terurut (+ dead-letter; 401/403 TIDAK pernah di-retry — picu
rotasi/dead-letter, tampilkan ke operator). Retry lain: backoff eksponensial
untuk network/5xx/rate-limit. Anti-spam sekaligus anti-hilang: match yang sama dalam 120 dtk tidak di-enqueue ulang (kehadiran pertama tetap mengalir idempoten); SATU kegagalan transient (mis. 503 slot sibuk) di-retry sekali ~1 dtk dengan track id lingkup-burst yang sama agar burst sekali-lewat tak hilang; dua gagal beruntun tetap drop (fail-fast). Guard duplikat hanya men-stamp SETELAH `outbox.enqueue` sukses — `OutboxFullError` return tanpa stamp sehingga frame/burst berikut me-retry; stamp gateway hanya untuk burst `matched`. Baris outbox korup (parse gagal) dikarantina jadi dead-letter tanpa isi payload (`event_queue_row_quarantined`) agar satu baris busuk tak memacetkan antrean; dead-letter dibatasi (default 5000, tertua dipangkas, `purge_dead_letter` manual). Saat outbox penuh, event belum tersimpan. Frame/burst yang cocok berikutnya dapat mencoba lagi saat ada kapasitas dan sesi masih memenuhi syarat; jika orang sudah pergi atau sesi berakhir, pencatatan tidak dijamin. Gunakan fallback manual dan rekonsiliasi dengan Core sebelum melakukan koreksi. Frame burst gagal tidak disimpan; sampling kamera
lanjut. Auth: bearer device high-entropy per device, provisioned sekali admin;
renewal overlap 24 jam via `token_file` (Linux: replace atomik, owner-only;
Windows service: ACL akun service).

AI_EDGE: native di PC lab; enumerasi index kamera, buka mode requested
(resolusi/FPS), `recognition-core` dengan frame stride (capture cadence ≠
sampling detector). Model YuNet/SFace dari path lokal (installer commissioning
download + checksum; runtime tidak download). Core mendeteksi semua wajah,
lalu memilih hanya satu foreground bila satu-satunya wajah lolos ukuran minimum
atau ukurannya jelas dominan atas wajah lain (default rasio ukuran tampak 1.8).
Rasio itu hanya perkiraan relatif untuk kamera RGB tunggal, bukan jarak fisik
atau ambang identitas; perlu diuji dan disetel pada posisi kamera sekolah.
Dua wajah yang sama-sama cukup besar tetapi tidak jelas berbeda ukuran tetap
`multiple_faces` dan menghapus bukti temporal, sehingga tidak ada auto-accept.
Target wajah yang berubah juga dibatasi oleh reset temporal saat Top-1 siswa
berubah. Kualitas hanya diperiksa penuh pada satu target terpilih agar wajah
latar tidak ikut masuk ke embedding/matching.
Quality/sampling/temporal/margin
terkalibrasi dari dashboard per device (poll 15 detik, revision reported,
cache non-biometrik untuk restart saat outage). Versi gallery yang tidak berubah
boleh tetap lebih tua dari sesi; freshness offline diperpanjang dari fetch
sukses/HTTP 304 dan tetap dibatasi akhir sesi serta `cache_max_offline_seconds`.
Single camera track; tolak
frame nol/multi-wajah. Gallery memory scope device+sesi+model/version; expiry
= min(provider expiry, akhir sesi, `cache_max_offline_seconds` default
300 dtk); restart saat offline → fail-closed (outbox SQLite tetap durable).
Outbox hanya kontrak event allowlisted + `event_id` (tolak field ekstra:
image/crop/embedding/kredensial). Event diterima-tapi-respons-hilang → retry
key sama, API kembalikan hasil tersimpan. Event sesi-yang-sudah-tutup tetap
auditable, tanpa attendance.

Preview pra-sesi AI_EDGE: endpoint loopback `127.0.0.1:8765`, hanya saat
browser operator (ADMIN/LABORANT) di host yang sama + token singkat lokal
(setelah validasi bearer operator ke Core API); tidak ada listener untuk
STB_GATEWAY. Sampling YuNet + quality assessor maks 1×/750 ms; overlay oval
hijau (lolos face-size/sharpness/brightness) vs amber (sesuaikan framing/
pencahayaan) — hijau bukan match identitas. Nama kandidat/frame/template hanya
di memory; layar depan publik hanya menampilkan roster + hasil final setelah
Core API konfirmasi. Threshold belum terkalibrasi → recognition dijeda
(`waiting_for_calibration`), preview tetap jalan.

FaceMesh browser menampilkan maksimal tiga wajah; peran foreground/background/
ambiguous berasal dari diagnostik agent dan dipasangkan dengan mesh berdasarkan
IoU bbox, bukan urutan daftar detector. Hanya wajah utama yang mendapat mesh
478 titik penuh; wajah latar/ambigu mendapat kontur oranye ringkas untuk
mengurangi beban render. Kiosk tetap tidak menampilkan nama kandidat.

Log diagnostik dev: `PRESENSI_EDGE_PERFORMANCE_LOGS=1` → record JSON
`edge_performance_window` tiap 10 detik (FPS capture/preview, p50/p95 per
tahap; tanpa nama/skor/frame/embedding/token). Liveness contoh disabled;
kandidat anti-spoof belum cleared (lihat models.md). Semua angka performa
menunggu hardware nyata: **MANUAL HARDWARE TEST REQUIRED**.
