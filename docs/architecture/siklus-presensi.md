# Siklus Presensi: Sesi, Keputusan, Laporan, Dashboard, Enrollment

`recognition_events` (evidence audit, selalu disimpan) berbeda dari
`attendance_records` (keputusan final, hanya lahir setelah validasi).
Satu event dipakai maksimal satu record; record manual tidak memakai event.

## Lifecycle sesi

Sesi adalah instance runtime bertanggal dari jadwal mingguan. Hanya jadwal
aktif untuk weekday + tanggal efektif berjalan yang bisa dibuka. Guru membuka
sesi jadwalnya sendiri; ADMIN/LABORANT bisa membuka sesi eligible untuk
operasi. Route sesi butuh `SESSION_OPERATE`.

Mode pembukaan per guru (`opening_mode`: `automatic`/`manual`, default
`manual`; lihat ADR-003): worker auto-open hanya untuk guru mode `automatic`
(dalam jendela yang dikonfigurasi, maks 15 menit sebelum/sesudah jam mulai).
Guru boleh membuka sesi kapan pun, termasuk di luar jendela otomatis — sesi
paksa ini berstatus **`manual_override`** agar dashboard/audit menunjukkan
intervensi guru. Auto-close pada jam akhir jadwal berlaku untuk `active` DAN
`manual_override` (worker lifespan tiap 10 detik, `closed_at` = jam akhir lokal
jadwal); guru tetap bisa close manual kapan pun. LABORANT dibatasi penugasan lab
(`laborant_lab_assignments`) + grant per akun; tanpa lab/session grant,
operasi sesi ditolak 403 dan dashboard menampilkan empty state.

Membuka sesi membuat baris `attendance_sessions` + menyalin siswa aktif kelas
ke `session_students` dalam satu transaksi (nomor/nama snapshot immutable;
perubahan roster belakangan tidak mengubah snapshot). Grace period
dikonfigurasi 0–1440 menit, default 15 menit. Satu sesi aktif per jadwal
dijaga 3 lapis: SELECT-guard, `except IntegrityError → 409
session_already_active` (pre-check saja tak menahan race konkuren), dan
partial unique index di database; UI menangani 409 dengan pesan konflik
(antar-klien yang membuka bersamaan, satu menang satu 409, tanpa sesi ganda).

UI `/app/sessions`: daftar jadwal yang bisa dibuka hari ini, grace
terkonfigurasi, status sesi, roster count, akhir terjadwal, aksi close manual.

## Ingest event-ke-record

Operator: `POST /api/v1/attendance/recognition-events`; device:
`POST /api/v1/devices/{device_id}/recognition-events` (kredensial device).
Body: event UUID, device/sesi/kandidat, outcome AI, similarity/confidence,
hasil liveness opsional, capture timestamp, model name/version. Tidak menerima
atau menyimpan image/embedding.

Endpoint menyimpan setiap event yang valid sebelum memutuskan presensi final.
Outcome `ambiguous`/`no_match`/`error` hanya evidence audit. `matched`
membuat record hanya bila 6 syarat lolos (urutan evaluasi sama dengan
`attendance_decision`: akses dulu, lalu device/sesi/roster/match/duplikat):

0. ingest manusia oleh TEACHER non-ADMIN berada dalam jadwalnya
   (`session_not_accessible`; jalur device bearer melewati cek ini via scope);
1. device aktif, kamera on, dan lab-nya sama dengan lab jadwal sesi
   (`device_inactive`, `device_camera_disabled`, `device_laboratory_mismatch`);
2. sesi aktif saat API memproses event (`session_inactive`);
3. kandidat ada di snapshot `session_students`
   (`student_not_found`, `student_not_in_session_roster`);
4. outcome `matched` dan cek liveness yang dilaporkan lolos (liveness opsional
   sampai kebijakan deployment mewajibkan; reported-fail menolak)
   (`recognition_not_matched`, `liveness_failed`);
5. belum ada record untuk student+sesi itu (`attendance_already_recorded`).

Core API tidak memilih threshold similarity; konfigurasi recognition harus
menghasilkan outcome `matched` dari kebijakan terkalibrasi.

Batas grace: sesi auto-open (dibuka worker, `opened_by_user_id` NULL) dihitung dari
**jam mulai jadwal**; sesi yang dibuka manual dihitung dari **`opened_at`**.
Keduanya memakai **capture time** (bukan waktu terima API) agar delay jaringan
adil. Tepat/pada batas = `present`, lewat = `late`.

`event_id` adalah idempotency key: replay payload sama → keputusan/record asli;
key sama isi beda → 409. Event baru untuk siswa yang sudah tercatat tetap
disimpan dengan reason `attendance_already_recorded`; constraint UNIQUE
database adalah penjaga akhir anti-duplikat. Insert event DAN insert record
masing-masing dibungkus savepoint: duplikat `event_id` yang lolos pre-check
(antar-sesi/tanpa row-lock) tidak meledak 500 — pemenang di-re-query dan
respons me-replay keputusannya (`409 event_id_reused` bila isi beda);
pelanggaran UNIQUE record ditangkap, audit tetap commit, respons melaporkan
reason duplikat bersih.

Presensi manual guru: `POST /attendance/sessions/{id}/manual-marks`
(`SESSION_OPERATE` + kepemilikan jadwal guru; body `{student_id,
status: present|late|absent|excused, note?}`) menulis `AttendanceRecord`
`source='manual'`, `recognition_event_id=NULL`, `device_id=NULL`,
`marked_by=<guru>` + audit `attendance.manual_marked`. Validasi: sesi berjalan
(`active`/`manual_override`), roster snapshot, duplikat. UI guru menampilkan
tombol tandai manual per siswa yang belum tercatat.

> Status implementasi (2026-11): alur koreksi berjenjang di bawah ini
> DIHAPUS. Pengganti: `POST .../manual-marks` memperbarui record yang sudah
> ada secara langsung (guru/aslab pada sesi kewenangannya, tercatat di audit
> sebelum/sesudah). Tidak ada `ATTENDANCE_CORRECT`, tabel
> `attendance_corrections`, endpoint `/corrections`, atau halaman
> `/app/corrections`.

## Koreksi kehadiran + putusan ADMIN (DIHAPUS — arsip desain)

`POST /api/v1/attendance/corrections` (`ATTENDANCE_CORRECT`; guru/laboran
sesuai scope+grant): kasus (a) record ada → `attendance_record_id` +
`corrected_status`; kasus (b) pasangan sesi+siswa tanpa record (Alpha turunan,
hanya sesi tutup — sesi aktif → 409 `session_still_active`, pakai tandai
manual). `previous_status` otomatis, `reason` wajib, awal `pending` + audit;
salah-identitas memakai `incident_ref` bersama (2 keputusan atomik). Satu
pending aktif per target; pending tidak mengubah rekap/laporan/EWS.

Putusan hanya ADMIN: `POST …/corrections/{id}/decision` (lock baris
`FOR UPDATE`, cek ulang akses + status dasar, terapkan atomik + audit
sebelum/sesudah, pertahankan ID record/sumber/tautan event; approve kasus b
membuat `AttendanceRecord` manual). Tolak wajib `decision_note` (422 bila
kosong). UI: `/app/corrections` (antrean + detail tiket + tombol
Setujui/Tolak + validasi client).

## Laporan

`GET /api/v1/reports/attendance` (agregat) dan
`/attendance/records` (baris paginasi). Filter: `starts_on`, `ends_on`,
`student_id`/exact `student_number`, `class_id`, `laboratory_id`,
`session_id`, `status`. Batas tanggal kalender lokal inklusif di `timezone_name`
(default `Asia/Jakarta`) → rentang UTC half-open atas `opened_at` sesi.

Semantik baris dari `session_students` (snapshot; nama/NIS + kelas/lab dari
jadwal sesi; sesi cancelled dikecualikan). Baris ber-record memakai status
record; tanpa record = `not_recorded` saat sesi aktif, `absent` setelah sesi
ditutup (siswa in-progress tidak dilaporkan Alpha dini). `total_rows`
menghitung student×sesi.

Akses: ADMIN semua jadwal; TEACHER (`REPORTS_READ`) dibatasi jadwal miliknya
di summary, halaman, dan ekspor. Default 25 baris, maks 100; indeks B-tree
`opened_at`. Ekspor `.../export?format=csv|xlsx` (maks 50.000 baris): CSV
UTF-8 BOM, nilai berawalan penanda formula diberi apostrof anti-eksekusi.
Halaman laporan meminta CSV dengan pemisah titik koma untuk Excel Indonesia.
API tetap memakai koma jika parameter `csv_delimiter` tidak diberikan.
Pilih XLSX untuk menjaga angka nol di awal NIS ketika dibuka di Excel.
Kolom `Status` pada CSV dan XLSX mengikuti label di halaman laporan. Nilainya
Hadir, Terlambat, Alpha, Izin, atau Belum tercatat. Filter dan respons JSON
tetap memakai kode `present`, `late`, `absent`, `excused`, atau `not_recorded`.
Laporan guru memakai NIS/NISN, nama siswa, nama kelas, dan nama laboratorium.
ID internal serta kode kelas dan lab tidak disertakan. Kolom `Sumber presensi`
membedakan pengenalan wajah, pencatatan petugas, dan pencatatan otomatis.
Tanpa catatan, sesi yang masih dibuka menampilkan “Menunggu presensi”.
Setelah sesi ditutup, sumber Alpha menjadi “Otomatis saat sesi ditutup”.

Waktu mengikuti zona laporan (WIB di halaman web). CSV menggunakan format
`DD/MM/YYYY HH:MM:SS` dan XLSX menyimpan nilai tanggal dan jam. Kolom
`Sesi dibuka` menunjukkan awal sesi. `Waktu datang` kosong jika tidak diketahui.
`Terakhir dicatat` menunjukkan waktu pencatatan atau koreksi terakhir.
Untuk status Terlambat, jumlah menit dihitung sejak sesi dibuka hingga siswa
datang, tanpa mengurangi waktu toleransi. Jika waktu datang tidak diketahui,
jumlah menit juga kosong.
Kolom `Catatan` memuat `note` manual-mark guru (baris JSON + CSV/XLSX + UI
laporan; record recognition tidak punya note).

## Peringatan dini kehadiran (daftar pantauan manusia)

`GET /api/v1/reports/attendance/at-risk` mengagregasi roster
`session_students` + `attendance_records` dalam jendela hari (batas lokal
`timezone_name`, default `Asia/Jakarta`) menjadi daftar pantauan per siswa:
`total_sesi` (sesi status `cancelled` dikecualikan), `Alpha` (status `absent`
pada sesi closed, atau tanpa record pada sesi closed), `terlambat`,
`absence_pct`, `last_absent_at`, dan `reasons` (`tingkat_absen` bila
`absence_pct >=` ambang, `sering_terlambat` bila `late_count >=` ambang).
Sesi masih open (`not_recorded`) tidak dihitung Alpha agar sesi berjalan tidak
memflag siswanya; `excused` tidak dihitung Alpha. Ambang efektif = parameter
query bila dikirim, bila tidak = kebijakan tersimpan; respons selalu
menggemakan ambang + revisi policy agar dasar flagging transparan.
Waktu `generated_at` juga menjadi batas penutupan untuk penghitungan Alpha
dan bukti Alpha di panel detail; sesi yang baru ditutup setelah batas itu
tidak ikut. Sesi tertutup lama tanpa `closed_at` memakai waktu buka sebagai
cadangan. `last_absent_at` memakai waktu penutupan sesi Alpha terakhir,
termasuk Alpha yang dikoreksi manual, bukan waktu koreksi disimpan.
Batas waktu ini tidak memulihkan versi lama catatan presensi yang
kemudian dikoreksi. Nama, nomor siswa, dan kelas diambil bersama dari
snapshot roster sesi terbaru yang masuk filter dan cakupan pembaca; riwayat
roster tidak diubah. Jika hasil memiliki peringkat dan nama yang sama,
urutan akhir mengikuti ID siswa agar paginasi stabil.

Ambang dikonfigurasi lewat `GET/PUT /api/v1/reports/attendance/at-risk/policy`
(reuse tabel `runtime_configuration_versions`, TANPA migrasi baru; perubahan
PUT diaudit sebagai `runtime_configuration.published`). Nilai awal hanyalah
titik awal usulan sekolah yang wajib dikalibrasi/ditetapkan pihak sekolah,
bukan angka final.

Makna: daftar ini murni pantauan manusia, BUKAN sanksi — tidak memblokir
presensi, tidak ada notifikasi eksternal (email/WA) di tahap ini. Tindak
lanjut (U-02, F-10) dicatat via `…/follow-ups` + drawer EWS (`ews_follow_up`
untuk catat/selesai). Akses baca memakai `REPORTS_READ`/`EWS_READ`
(ADMIN semua; guru jadwal/kelas miliknya; laboran lab penugasan + grant);
ubah policy butuh `MANAGE_SETTINGS`. Skema dan UI tidak memuat skor AI,
similarity, embedding, atau foto.

## Live dashboard

Guru memuat sesi aktif, snapshot awal
`GET /api/v1/sessions/{session_id}/dashboard`, lalu
`WS /api/v1/sessions/{session_id}/updates`. Setiap pesan `snapshot` diterapkan
ke state halaman (summary, devices, 10 recent activity) tanpa reload; browser
reconnect otomatis + fetch snapshot segar saat ganti/refresh sesi.

Protokol WS: tanpa kredensial di URL; frame JSON pertama
`{"type":"authenticate","access_token":"<short-lived>"}`. Frame pertama wajib
tiba dalam 5 detik. Tutup: `4401` (auth invalid), `4403` (forbidden),
`4404` (sesi tak terakses). Scope = scope operasi sesi. Server recek
akses/kedaluwarsa token selama streaming. Klien: `4401` → stop + redirect
login (tanpa reconnect storm); `4403`/`4404` → error final tanpa retry;
tutup lain → reconnect backoff eksponensial + jitter (anti-thundering-herd),
reset tiap pesan live/ganti sesi.

Polling snapshot default tiap 2 detik (`PRESENSI_SESSION_DASHBOARD_POLL_SECONDS`, warisan `SESSION_DASHBOARD_POLL_SECONDS`,
clamp 0,25–30). Online window device
`PRESENSI_DEVICE_HEARTBEAT_TIMEOUT_SECONDS` (default 60, clamp 5–3600;
`DEVICE_ONLINE_THRESHOLD_SECONDS` fallback lama). Summary: roster size,
`present`, `late`, `not_present` (= roster − present − late). Status device
dari lab jadwal sesi: Online (aktif + heartbeat segar + kamera online),
Warning (heartbeat segar tapi kamera non-online), Offline. Pesan WS hanya
display field (count, label, timestamp, ringkasan) — tanpa image, embedding,
atau metadata template. Token hanya di frame pertama, tidak di query/log.

## Enrollment

Layar operator untuk ADMIN/LABORANT: pilih kelas aktif, tinjau status template
per siswa (`not_enrolled` / `enrolled` / `needs_reenrollment` dari metadata;
endpoint status tidak mengembalikan image/embedding/model/quality score),
buka kamera, lalu capture 4 frame setelah countdown 3 detik. UI memandu posisi
lurus, sedikit ke kiri, sedikit ke kanan, lalu kembali lurus; tiap arahan tampil
sebelum frame diambil. Panduan ini membantu variasi sampel, bukan syarat pose
atau pemeriksaan liveness. Server tetap menilai satu wajah, ukuran, ketajaman,
dan pencahayaan; minimal 3 dari 4 frame harus lolos. Operator mengonfirmasi
identitas sebelum lanjut ke siswa berikut. Stream berhenti saat ganti/tinggalkan
kelas, batal, atau konfirmasi identitas.

`POST /api/v1/enrollments/captures/review` menerima 3–10 gambar dalam batas
ukuran. Review menerapkan pemeriksaan format, satu wajah dan kualitas; ia
tidak membuat template atau mengubah galeri. Peringatan kemiripan tidak
mengungkap identitas kandidat. Operator mengonfirmasi melalui
`POST /api/v1/enrollments/captures/confirm` dengan bukti review dan tangkapan
yang sama. API memeriksa ulang izin, kesesuaian tangkapan, dan keadaan model;
hanya confirm yang dapat menyimpan 3–5 embedding terbaik yang terenkripsi
AES-256-GCM. Raw frame dibuang. Klien lama di `/enrollments/captures` harus
memenuhi kontrak konfirmasi; unggahan sekali tidak mengaktifkan template.
Re-enroll: cabut semua template aktif sebelum set baru. Pencabutan diaudit.
Keyring wajib tersedia dan kegagalan enkripsi/dekripsi menghentikan proses.

E2E memakai stream canvas sintetis + mock API (status/countdown/konfirmasi/
revoke/next-eligible) tanpa imagery siswa; tidak memvalidasi akurasi
biometrik. Aset model lokal + duplicate-warning threshold terkalibrasi tetap
input deployment.
