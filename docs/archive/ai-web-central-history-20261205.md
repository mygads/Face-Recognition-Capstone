# Arsip historis AI Web Central

> Snapshot panduan lama dari main 66e54f5c. Status, konfigurasi dan hasil uji
> historis di bawah bukan instruksi deployment terkini. Gunakan [panduan aktif](../ai-web-central.md)
> dan [status operasional](../operations-status.md).

# AI Web Central

AI_WEB_CENTRAL is the browser-only camera profile. Core API, PostgreSQL, and private AI inference run on the server. A teacher, laborant, or other authorized session operator opens a session, selects the browser camera, confirms supervised use, and obtains a short-lived lease. No native edge/STB agent or device token is installed on that camera.

## Profile selection

| Mode | Camera side | Inference side |
| --- | --- | --- |
| AI_EDGE (edge) | Native PC agent | Lab PC |
| AI_CENTRAL (central) | Native STB gateway | Private server |
| AI_WEB_CENTRAL (web-central) | Authenticated browser | Private server |

Use one explicit profile per deployment. Stop the old stack before switching. Keep backups and do not delete database volumes. Legacy installations with no explicit profile keep compatibility with the older native protocols; production and local Compose pass the profile explicitly.

## Windows local development

Prerequisites: Git, Python 3.11+, Node/npm as specified in apps/web/package.json, Docker Desktop and working WSL2. Run Mulai-Presensi-Web-Central.cmd or:

    py -3 scripts/start-local.py --profile web-central

This uses Docker for PostgreSQL/Core/AI and Vite on localhost. The existing Edge native launcher remains Edge-only. A browser on another device requires HTTPS with a trusted certificate; do not expose the local dev stack. The launcher creates the ignored .env and private service credentials if absent. It does not grant biometric approval automatically.

To stop the local stack, first stop the Vite process (Ctrl+C), then:

    py -3 scripts/dev.py dev-down

Do not add -v to Compose down. Existing data remain in the database volume.

## Ubuntu server

Review docs/deployment.md and docs/security-and-privacy.md first. Use the production base compose.ai-edge.yml plus the browser overlay compose.ai-web-central.yml (the overlay explicitly sets web-central and adds the AI service). Do not combine the STB overlay and browser overlay.

Copy infra/deployment/ai-web-central.env.example to a protected private environment file outside Git. Replace its placeholders and generate independent random Core/AI capture secret and configuration-sync secret. Store them in the school secret vault. Set the approved model directory, enrollment model version, database owner/application credentials and release tag.

From repository root, for an operator-managed production deployment:

    docker compose --project-directory . --env-file /secure/path/ai-web-central.env -f infra/deployment/compose.ai-edge.yml -f infra/deployment/compose.ai-web-central.yml config --quiet

Use the production provisioning/migration/bootstrap steps in docs/deployment.md with those same Compose files and env file. Build/serve the Vue production bundle using the existing Nginx HTTPS vhost and same-origin /api/ proxy. Publish only the intended HTTPS frontend and API proxy; do not proxy /internal/web-capture or publish the AI service port. The browser binary burst is capped at about 2.5 MiB; allow a 3 MiB request body on the browser attempt route, avoid request-body logging and disk spooling, and keep an appropriate upstream timeout. Keep camera permissions restricted to the same origin. HTTPS is required except on localhost.

## Release gates and use

The capture switch PRESENSI_WEB_CAPTURE_APPROVED defaults to false. It is an operator deployment decision, not a test bypass or a substitute for school authorization, consent and data protection review. Set it true only after the school authorizes the use and the approved model, similarity/margin calibration, mandatory liveness configuration, and physical acceptance tests are ready. The operator approval is a persistent deployment setting, not a repeated per-camera confirmation. The initial installer still defaults to false. Model calibration, authorization, enrollment consent and runtime readiness remain separate checks; retaining deployment authorization does not validate changed model files or settings. The upgrade procedure carries forward an existing true approval only if the deployed Core/AI image IDs, frontend files and deployment configuration are identical. It never changes false to true; changed runtime artifacts require review. The AI worker pool refuses recognition when liveness is not enabled and required, or model configuration is not ready. Use approved anti-spoof models and thresholds; the repository does not prescribe guessed values. A passive liveness model cannot guarantee resistance to every presentation attack.

Enroll approved participants in the appropriate class and open the scheduled session. Select the session detail and **Presensi kamera browser**. Select the camera, confirm supervised use, and click **Aktifkan kamera**. Use fullscreen if operating a supervised kiosk. Scan one participant at a time; local landmarks guide positioning, not identity decisions. If the browser does not support the landmark worker, use the explicit **Pindai peserta** control. A guest-facing public display does not receive capture permission; an authenticated operator is required. No automatic or unsupervised background recognition. Manual attendance is the fallback when consent, camera, model or network is unavailable.

## Laboratory PIN kiosk and preview

On /presensi, choose the laboratory and enter its PIN to authorize the
supervised kiosk. No staff login or manual device registration is required.
The camera starts automatically; an approved active session enables
attendance, otherwise the camera waits for the session. Refresh in the same
tab restores an unexpired activation. A separate scoped capture grant is
issued on PIN activation; the older read-only display token cannot be used
for capture. The grant has a fixed expiry and is invalidated by PIN changes.
Fullscreen hides the camera selector and reset action; the X exits fullscreen.
The picker is shown only when more than one physical camera is available.
Authenticated enrollment operators can use identity-only preview even when
no attendance session is open, subject to the global AI approval and model
readiness gates. Public anonymous preview remains local-only.

The PIN capture lease schema adds migration b24d9e0f5123. Do not use the
no-schema-change pilot upgrade script for this migration; schedule a
controlled backed-up maintenance window with no open sessions.

## Data flow and limits

* Preview stays local. An attempt sends five distinct JPEG frames in an application/octet-stream body (big-endian count and length fields); browser edge long side up to 960 px.
* Core checks user, scope, open session, lease, camera status and attempt ID. Leases expire after 5 minutes and renew every 30 seconds while active. A new operator lease supersedes the previous one. Stop/tab hide/account or session change closes the camera and revokes the lease.
* Core sends only an exact roster revision and on cache miss its decrypted compatible templates to a private authenticated AI endpoint; never exposes templates to the browser. The gallery is restricted to that session, capped at 3,000 templates, and requires at least two distinct enrolled identities.
* AI uses a bounded pool of independent workers (default 2, configurable 1-8); busy requests fail promptly rather than waiting in an unbounded queue. JPEG decode, multi-frame consensus, calibrated similarity/margin, and mandatory liveness run centrally. An exact normalized matrix cache expires after 30 seconds; cache entries are bounded. All images are handled in memory by the application.
* Core rechecks the lease, scope, active gallery revision and operator before committing through the shared attendance decision path. Same attempt is idempotent; repeated successful scans return the original attendance timestamp and status. No automatic new upload on an ambiguous HTTP response: retrieve the attempt receipt. Closing the browser is not a transactional guarantee that an already committed scan is undone.
* Browser receipt rows become eligible for cleanup 24h after the lease expires (on subsequent lease creation or the periodic retention sweep). Existing attendance and recognition retention policies remain authoritative.

## Test / acceptance checklist

Automated synthetic tests: binary framing, matcher ranking, private inference, authorization, session/lease/template revocation, duplicate receipts, malformed frames, multiple-face rejection, spoof-result rejection, worker admission and schema migration. UI unit/build and regressions cover shared app behavior. The synthetic tests do not establish actual biometric accuracy, model liveness quality, end-to-end latency with a physical camera, production HTTPS behavior or load capacity.

Before a real lab deployment, verify model files and versions, consent and fallback, the actual Windows/Android browser and webcam, correct and repeated attendance, multiple people, denied permission, tab hide and session close, lighting, false acceptance/rejection and authorized presentation-attack testing. Measure p50/p95 from camera to receipt, success/error/busy counts and resource consumption at the expected concurrent station count. Compare baseline binary HTTPS with a progressive transport in a separately reviewed benchmark before adopting the more complex transport; baseline does not claim to be the fastest possible transport.

Design background: docs/adr/ADR-004-browser-only-central-proposal.md. This implementation is a guarded pilot until real-world acceptance is complete.

## Capped home-server pilot (4 vCPU / 6 GiB)

Apply `infra/deployment/compose.resources-4c6g.yml` last to the production base, Web Central, static frontend and optional Cloudflare-origin overlays. Runtime service caps: DB 0.5 CPU/1792 MiB; Core 0.75 CPU/1024 MiB; AI 2.5 CPU/3072 MiB; web 0.25 CPU/256 MiB. No additional swap. AI uses two workers, single-thread OpenCV/BLAS and one ONNX Runtime intra-op thread per model worker. This is a starting configuration, not a proven real-camera capacity guarantee. Build images on the workstation and transfer to Ubuntu. Only run migration/role seeding while the runtime services are stopped (DB may remain up).

The guarded pilot installer `scripts/deploy-web-central-pilot.sh` expects a release directory named by the commit hash under a private base directory's `releases/`, production images tagged with that hash, a built `apps/web/dist/`, and model files in the base's `models/` folder. It creates a protected independent environment and new database, applies the 4c6g overlay, performs migrations and seed roles, starts the four services and inspects actual Docker resource limits. It refuses to migrate concurrently with live app services. Create the initial admin interactively with the production `presensi_api.auth.create_user` command, and do not reuse the development bootstrap password. Keep approval false until acceptance.

The official Open Model Zoo anti-spoof-mn3 ONNX artifact is available for evaluation (12,270,179 bytes, SHA-384 `6de4534964b723397b3e8c995cadcf43bc007cc2f9930b95ae25f76adccece5d1d4d058d0b15117b9e4a9f758424f92a`): https://storage.openvinotoolkit.org/repositories/open_model_zoo/public/2022.1/anti-spoof-mn3/anti-spoof-mn3.onnx . Official manifest: https://github.com/openvinotoolkit/open_model_zoo/tree/master/models/public/anti-spoof-mn3 . Verify the checksum and license before provisioning. An available model is not a calibrated model. No threshold is selected here.

Browser capture retries only explicit busy receipts, at most twice, with jittered backoff, fresh frame burst and new attempt ID. It does not retransmit an ambiguous commit; it resolves the original receipt instead. Auto retry requires one locally detected face to remain in view; use manual retry if the limit is reached. The local-only camera test (/app/browser-camera-test, or Sesi Presensi > Uji kamera browser) requires operator login and an explicit click. It has no attendance lease, no frame upload, no identity lookup, and works before approval. Stop or hide the tab to release the camera. Physical users must personally approve access and verify devices.

For Cloudflare, attach only the web origin to the existing connector network; the published application service URL is the internal web alias (e.g. http://presensi-web-central-web:80). Never publish API, AI or database ports separately. Access is optional; the owner chose direct public HTTPS with application login for this pilot. Retain application authentication, role checks, login rate limits, secure session cookies, PIN-protected kiosk access and fail-closed biometric approval. Verify anonymous access is denied on protected API routes and docs/internal routes are not published.

## Verified Cloudflare home-server pilot

The isolated Compose project presensi-web-central runs release fe1a838a with four healthy containers, total hard caps of 4 vCPU and 6144 MiB, no extra swap, and no OOMKilled flags. Latest QA commit 9a65df51 passed [Quality checks](https://github.com/mygads/Face-Recognition-Capstone/actions/runs/47155931810).

Cloudflare account Genfity: existing healthy home-server-genfity tunnel. Added only absen.genfity.my.id -> http://presensi-web-central-web:80. Cloudflare confirmed route and DNS record creation. The initially created Presensi Web Central Pilot Access application was removed at the owner's request, and Protect with Access (tunnel-side JWT validation) was disabled only for the absen route. Other tunnel routes and Access applications were preserved. The application's own login is the access boundary.

Google and Cloudflare DNS-over-HTTPS both resolved the public hostname; Windows normal DNS subsequently resolved it too. TLS certificate validation succeeded. After removing Access, direct public HTTPS checks succeeded: / and /health returned 200, /api/v1/auth/me and /api/v1/browser-capture/capabilities returned 401 without login, /docs and /internal/web-capture/burst returned 404. Negative login with a nonexistent synthetic account and anonymous session refresh each returned 401. The live API reports secure session cookies enabled, a 15-minute access token and 24-hour session TTL. TLS verification succeeded. All four Docker services remain healthy.

Open https://absen.genfity.my.id/ directly, then use the initial admin account and change its one-time password. No Cloudflare Access sign-in is required. The initial credential is in the private server file ~/presensi-web-central/initial-admin.txt (0600); do not put it in issues or chats. Use Sesi Presensi > Uji kamera browser (lokal) for non-uploading device diagnostics. Authenticated public login and physical laptop/HP UAT are not yet verified. Capture approval remains false until consented representative calibration, real accuracy and real-camera load acceptance pass. Legacy AI Central STB cross-class preview is still a separate outstanding feature.

## Ingress, preview, dan pengukuran performa

- Nginx membatasi login dengan bucket global 2 request/detik (burst 12) dan per-IP 30 request/menit (burst 10), body login maksimum 16 KiB. Core tetap memeriksa rate limit akun/IP. Respons yang dibatasi berupa JSON 429. Pada jaringan sekolah yang memakai NAT, pengaturan ini merupakan baseline dan harus dievaluasi terhadap jumlah login sah pada jam sibuk.
- Overlay Cloudflare mempercayai hanya hostname connector yang ditentukan oleh PRESENSI_CLOUDFLARED_PROXY_HOST (default cloudflared). Nginx menimpa, bukan meneruskan, header X-Forwarded-For yang berasal dari klien. Connector harus bisa di-resolve oleh Nginx pada saat startup/reload. Jika IP connector berubah, reload/recreate web setelah memverifikasi alamatnya. Core hanya mempercayai CIDR jaringan privat Compose yang diberikan lewat PRESENSI_TRUSTED_PROXY_CIDR; jangan menggunakan wildcard. Installer pilot mendeteksi subnet proyek sendiri setelah database aktif. Untuk upgrade existing, verifikasi network label, subnet dan connector terlebih dahulu.
- HSTS baseline satu hari; CSP enforcement masih perlu diuji kompatibilitasnya dengan WASM/worker dan preview lokal Edge. Nginx menggunakan connection keepalive ke Core; tidak mengubah transport binary HTTPS.
- Menu Preview Kamera menentukan profil melalui endpoint capability yang sudah terautentikasi. Edge memakai preview yang ada; Web Central membuka uji kamera lokal tanpa lease atau upload; Central/STB menampilkan batasan yang benar dan link ke Perangkat. Profil tidak diketahui gagal tertutup. Ini bukan implementasi identifikasi lintas kelas pada STB.
- AI Setup membedakan keberadaan file model, kesiapan inferensi dan izin capture. Web Central tidak mengambil konfigurasi Edge/STB untuk perangkat virtual browser. Status lama ditandai jika refresh gagal.
- Jika landmark tersedia, pemindaian browser menghentikan pengambilan burst sebelum upload saat wajah berubah/hilang atau bertambah. Bila worker landmark tidak tersedia, pemindaian manual tetap melalui validasi server. Landmark tidak menggantikan liveness atau quality gate backend. Target worker visual mengikuti budget bersama 15 FPS, bukan jaminan FPS fisik.
- AI Service memiliki metrik agregat internal (GET /internal/web-capture/metrics dengan service credential): processed, busy, error, dan p50/p95 per tahap queue_wait, unpack, gallery, decode, inference dan total. Maksimum 256 sampel per tahap, reset saat pool direbuild. Tidak menyimpan frame, embedding, nama, NIM atau ID peserta. Jangan publish endpoint tersebut. P95 internal tidak mencakup jaringan browser, capture atau commit DB. Admission AI memakai FIFO dengan maksimum enam penunggu dan batas tunggu 250 ms; permintaan lain mendapat busy. Core tetap membatasi satu attempt per stasiun dan delapan admission serentak. Retry terbatas tetap berlaku; pemerataan end-to-end pada kamera fisik masih perlu diuji.
- Reproduksi smoke proxy secara terisolasi: python scripts/test-web-origin.py (Docker aktif; membuat network dan container sintetis sementara). Ini bukan penetration test terhadap hostname publik.

Kesiapan release: CI dan tes sintetis dapat membuktikan behavior kode; jangan menetapkan threshold atau mengaktifkan capture berdasarkan synthetic input. Uji kamera fisik, validasi liveness dengan dataset berizin, identifikasi lintas kelas STB, load nyata dan backup/restore rehearsal harus dinilai terpisah.


## Upgrade pilot dan hasil verifikasi

Rilis 0b1183d1 menggantikan fe1a838a dengan script upgrade-web-central-pilot.sh.
CI lulus sebelum deployment. Container PostgreSQL tetap sama; schema migrasi
tidak berubah. Empat container healthy, total 4 vCPU/6144 MiB, tanpa OOM.
HTTPS langsung tetap 200 pada halaman awal/health, API privat 401 dan
docs/internal 404; HSTS aktif. Capture approval tetap false.

Untuk upgrade tanpa perubahan schema: stage source/image/frontend dari commit
yang telah ditinjau di direktori releases/<revision>, lalu jalankan
bash scripts/upgrade-web-central-pilot.sh <revision> pada Ubuntu. Script
memverifikasi schema, revision, project dan health, tidak menghapus volume,
dan mencoba kembali ke image lama jika health check gagal. Tidak menjalankan
migrasi. Backup DB yang sah harus tersedia sebelum upgrade schema.
Setelah upgrade, operasi Compose wajib memakai dua --env-file: production.env
(rahasia asli) dan release-overrides.env (revision, dist, proxy CIDR, approval).
Jangan mengulang installer awal atau memakai file override dari release lain.
Rollback dapat memakai script yang sama menuju revision sebelumnya yang
kompatibel dan masih tersedia; rehearsal kegagalan rollback belum dilakukan.

UAT Chrome headful pada PC: tiga camera input fisik berhasil mengirim video ke
elemen video lokal 640x480 pada konfigurasi 15 FPS dan track dilepas setelah
pengujian; tidak ada frame disimpan atau diupload. Ini uji akses hardware,
bukan uji pengenalan peserta. HP fisik dan login publik autentik belum diuji.

Rehearsal PostgreSQL disposable: migrasi head, seed 3 role, 1 laboratorium
sintetis, pg_dump 465ms, pg_restore 1024ms, restart 3.12s. Count dan revision
sumber/restored sama. Jalankan python scripts/test-db-recovery.py --api-image
presensi-core-api:<tag> untuk mengulang. Script tidak menyentuh data produksi.

Benchmark forced compute: model asli YuNet/SFace/MN3, input non-person,
6000 template sintetis, 5 frame/burst, 2.5 CPU/3 GiB, 3 ronde per jumlah
stasiun. P95 termasuk antrean executor, bukan presensi end-to-end.

| Stasiun | 2 worker P95 ms | 3 worker P95 ms |
| ---: | ---: | ---: |
| 1 | 633.95 | 708.48 |
| 2 | 1089.42 | 735.20 |
| 4 | 2077.71 | 1601.11 |
| 8 | 3703.60 | 2361.08 |
| 16 | 5966.53 | 4608.26 |

Benchmark awal memakai matcher sebelum optimasi stable NumPy sort. Tiga worker
adalah kandidat evaluasi, bukan konfigurasi produksi yang sudah tervalidasi.
Model anti-spoof MN3 dan SFace masih perlu review lisensi operasional sekolah.
Kalibrasi 1:N dan liveness harus menggunakan data relawan berizin dan holdout
representatif; tidak ada threshold baru yang diaktifkan.

## Follow-up release verification

Commit db25d15c passed push CI (1078 Python tests, 5 skips; 571 Vue unit
tests; 83 Playwright). Manual CI also passed the native Windows smoke with
private PostgreSQL setup, two start/stop cycles and changed synthetic admin
password persistence. The production API and AI images were rebuilt on
the workstation, checked with pip check, and transferred using SHA-256.
Source and image archives were verified before deployment. Unchanged frontend
assets were reused from the previously reviewed release.

On the Ubuntu guarded pilot, the release was upgraded to db25d15c.
A controlled rollback to 0b1183d1 and return to db25d15c succeeded only after
checking no active attendance sessions. PostgreSQL container ID was unchanged
throughout. The script's automatic failure-triggered rollback path was not
fault-injected on the public service. All four containers are healthy,
4 vCPU/6144 MiB runtime caps remain in place, and public health returns 200.
Models are present, managed configuration applied, thresholds not configured
and recognition not ready. No biometric approval or threshold was changed.

The rebuilt Core image also passed a disposable PostgreSQL schema migration,
seed, backup/restore and restart rehearsal. Chrome on the PC verified login
redirect, responsive login form and reload without horizontal overflow on local
and public origins at 1366x768 and 390x844. This was unauthenticated testing;
the local bootstrap-credential login call still requires interactive approval.

For license review, OpenCV Zoo describes YuNet as MIT and SFace as Apache
2.0; the original MN3 model is MIT according to Open Model Zoo. The MN3
training dataset CelebA-Spoof limits use to non-commercial research and
restricts use of derived data. Retain the evaluation-only decision until
model provenance, exact asset license, school governance, and applicable
data protection requirements are reviewed. These notices alone do not approve
a production school biometric system.

Sources:
- https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet
- https://github.com/opencv/opencv_zoo/tree/main/models/face_recognition_sface
- https://github.com/openvinotoolkit/open_model_zoo/tree/master/models/public/anti-spoof-mn3
- https://mmlab.ie.cuhk.edu.hk/projects/CelebA/CelebA_Spoof.html

### Real private HTTP admission rehearsal (synthetic inputs)

Image db25d15c, network-disabled Docker on PC, 2.5 CPU/3 GiB, actual
YuNet/SFace/MN3 loaded, five non-person JPEGs/burst, 6000 synthetic vectors,
three rounds per group. No Core, DB, camera, or identity data. All 93 station
requests completed in each run, returning no student identity. Two deliberately
invalid requests in each run were rejected. Cold-cache and retry time are
reported separately by the harness.

| Concurrent simulated stations | 2 workers P95 final ms | 3 workers P95 final ms |
| ---: | ---: | ---: |
| 1 | 437.60 | 417.30 |
| 2 | 1182.57 | 1828.76 |
| 4 | 1763.40 | 1835.90 |
| 8 | 4660.43 | 3078.52 |
| 16 | 7309.19 | 4665.23 |

Busy responses summed across all load groups: 145 (2 workers), 99 (3).
An earlier run during simultaneous Docker build timed out when warming
the expired gallery before the 16-station group. The harness now uses a
new cache revision per group and both isolated reruns finished successfully.
The 5-second service inference timeout was not increased. A 3-worker
configuration is promising for heavy load, but not uniformly better at
small concurrency. Production remains at its reviewed configuration.
No claim is made for 16 live cameras, WAN, accepted-face latency,
operational accuracy, or full school capacity.

## Live pilot audit (2026-12-05)

Runtime db25d15c: all four Compose services healthy, restart count zero,
no OOM, 4 vCPU and 6144 MiB hard limits including no additional swap.
Database and AI have no published ports; Core and Nginx host bindings are
loopback only. All four use unless-stopped restart policy. Idle memory
snapshot: DB 40 MiB, Core 116.1 MiB, AI 49.14 MiB, Nginx 11.2 MiB.
This is not model-loaded production memory usage.

Twenty sequential fresh curl HTTPS /health requests from the Windows PC:
20/20 HTTP 200, median 186.70 ms, nearest-rank p95 216.43 ms, max
245.66 ms. Twenty sequential origin health requests from Ubuntu:
20/20 HTTP 200, median 6.54 ms, p95 7.22 ms, max 8.25 ms.
Chrome headless desktop/mobile viewport, one cold visit and reload per
viewport: login visible at 728/758 ms cold and 216/224 ms reload; cold
resource transfer 356 KiB in each viewport. Chrome observed HTTP/2 cold
and HTTP/3 reload, secure context and no horizontal overflow.
These are small smoke samples, not SLA or attendance measurements.

Public / and /health return 200; /api/v1/auth/me, browser-capture/capabilities,
sessions and admin/system/ai-readiness return 401 anonymously. /docs,
/redoc, /openapi.json and /internal/web-capture/metrics return 404.
HSTS (86400s), frame denial, nosniff, no-referrer and camera-only
Permissions-Policy present. No CSP observed; review report-only CSP and
explicit private/no-store caching of authenticated API responses before
wider rollout. Authenticated public UAT was not performed in this audit.

The latest prior CI (c9181366) had 19 failing tests at the WIB date boundary:
the shared device/runtime fixture created an active session with opened_at
two minutes before now, which can be on the previous local date. Existing
production expiration logic correctly closed that fixture session. Test
fixtures now choose a clock with sufficient time before/after local midnight;
the fixed Jakarta preview scenario still explicitly uses Jakarta. Added
20 boundary cases and aligned adjacent-preview/correction fixtures. Targeted
regression: 60 passed, no skips with disposable PostgreSQL, one dependency
deprecation warning. Only tests/docs changed; runtime behavior unchanged.

Live AI profile AI_WEB_CENTRAL, models_ready true, managed configuration
applied, thresholds_configured false, recognition_ready false, capture
approval false, liveness disabled/not required. Two workers, one ORT
intra-op thread. Do not use health latency or previous synthetic benchmarks
as evidence of operational recognition accuracy. Keep capture guarded until
consented evaluation, licensing and actual physical-camera acceptance.

## Follow-up release audit (2026-12-05)

Candidate changes: Core API enforces private/no-store on /api/ responses
and preserves repeated headers instead of collapsing them into a dict.
Nginx applies the same cache policy on proxied API responses and its own
login rate-limit errors. The initial CSP is report-only (no external
collector); enforcement is not claimed. Validate WebAssembly, workers,
camera and native loopback preview before enforcing it.

Windows targeted regression: 131 passed, 2 skipped (no disposable PostgreSQL
URL in that initial run). Nginx isolated smoke passed including cache headers,
report-only CSP, rejection of untrusted forwarded-IP headers, and login rate
limiting (9/20 synthetic requests blocked; not a capacity benchmark).
Platform guards address Windows mypy errors from Linux backup and POSIX
permission helpers; the non-Linux GPG helper fails closed. Targeted installer
and backup-platform tests: 55 passed, 16 Linux-only skips.

Separate database recovery rehearsal with existing db25d15c image and
disposable synthetic PostgreSQL: migrations/seed, schema and row-count
restore passed (dump 1184 ms, restore 1720 ms), restart preserved both
databases (5.51 s). Not a production backup, keyring restore or school
PC power-loss test.

Live public Chromium headless smoke from Windows, isolated contexts:
1440x900 login visible at 1226 ms; 390x844 at 761 ms. Both HTTP 200,
secure context, camera API present, no horizontal overflow or page error,
anonymous auth/me 401. No camera was opened and no credentials entered.
SSH showed all four existing db25d15c pilot containers healthy. The
candidate cache/CSP changes were tested locally; do not treat the old live
deployment as evidence of those changes.

See capstone-report-sync.md for the academic revision and acceptance
evidence matrix. Biometric approval, thresholds and production data were
not changed during this audit.

## 5 December 2026: guarded release and further acceptance

Push CI for 74291e5f passed (run 47412502369). Manual workflow 47492118885
passed all three jobs, including a fresh native Windows installation and
two clean start/stop cycles. These do not constitute a physical school
PC power-loss test.

Core image rebuilt with FastAPI 0.165.1/OpenTelemetry API 1.45.3; source
archive from exact commit, frontend rebuilt, and all three transferred
artifacts passed SHA-256. The previously deployed AI image db25d15c was
promoted under the 74291e5f deployment tag: its AI and recognition-core
Python source matched the target and the installed pin pair was already
identical; both images passed pip check. This is reuse of an equivalent
runtime, not an independent rebuild of the AI image at that revision.

After confirming zero active sessions, upgrade-web-central-pilot.sh
completed successfully. PostgreSQL container identity did not change,
all four services healthy, 4 vCPU/6 GiB hard caps/no additional swap,
no OOM, DB/AI private. Capture approval remains false.
Origin smoke: / and /health 200, protected routes 401, docs/internal 404.
Public Chromium on Windows: 1440x900 and 390x844 login screens loaded
in 2333/1395 ms, secure context, no horizontal overflow or page errors.
API auth/me anonymous 401 with private, no-store. CSP Report-Only present
with zero observed violations on those login screens; enforcement and
authenticated camera/WASM paths still require acceptance.
A requested temporary-account public role UAT was blocked by the remote
tool safety check. No workaround or real credentials were used.

### Transport overhead rehearsal

Run python tests/ai-benchmark/transport_benchmark.py --stations 1 4 8 16
--requests 20 --bytes 262144. Windows loopback TLS, identical random
payload, SHA-256 response verification, warmed persistent HTTP/1.1 and
WSS connections, no WebSocket compression, alternating protocol order.
The results were measured during other workstation build activity and
are not a network or inference capacity SLA.

| Concurrent stations | HTTPS p50 ms | HTTPS p95 ms | WSS p50 ms | WSS p95 ms |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 28.973 | 37.691 | 16.594 | 37.840 |
| 4 | 88.295 | 100.944 | 49.838 | 64.377 |
| 8 | 163.975 | 257.729 | 97.188 | 124.810 |
| 16 | 349.542 | 492.333 | 180.988 | 243.840 |

All 580 measured requests per transport returned the expected digest.
Keep binary HTTPS as the guarded baseline. WSS merits a controlled
network benchmark with the same browser payload, admission, inference
and receipt path before considering an application protocol change.

### Monitoring and dependency checks

Run python3 scripts/monitor-web-central.py on the Docker host. It reports
only project-scoped container CPU/memory/health/restarts/OOM and aggregate
private inference statistics. The private metric endpoint additionally
reports current worker occupancy and bounded FIFO waiting gauge in the
new candidate; no student identifiers or frames. Busy/error percentages
use processed+busy+error counts since pool initialization, stage P95
uses the bounded recent sample window. Missing pool or samples yield
unavailable/null, not zero. Live snapshot on the guarded pilot confirmed
all services healthy and inference unavailable (503, model not ready).
The added gauges require deployment of the subsequent candidate.

All four Python project lockfiles pass uv lock --check. Added CI lock
verification and weekly/manual dependency advisory checks on exported
lockfiles and npm package-lock. Local npm audit --omit=dev reported zero
advisories at this time. Project locks are advisory for the existing pip
Docker/Windows installers; a unified reproducible runtime install lock
and a complete vulnerability review remain separate work.

### Encrypted restore rehearsal

On the empty, guarded pilot, scripts/test-pilot-encrypted-restore.sh
--confirm-empty-pilot used actual pg_dump from the running DB, GPG AES256,
checksum and integrity verification, and pg_restore into a new disposable
network-isolated PostgreSQL instance. Dump/check and restore each took
approximately 1 second; revision and row counts matched before/after,
source was not mutated. Existing configured template keyring parsed
successfully (no active templates). The temporary archive and credential
were removed, along with the disposable container. This is not a retained
backup or proof that historical template keys can decrypt actual records.
Set up school-controlled durable credential custody and repeat with
approved data/realistic size before production acceptance.

New scoped regression suite: 25 tests passed (transport TLS, monitor,
private browser inference, biometric crypto and restore verifier);
Ruff and targeted MyPy passed. Remaining release gates include
authenticated public UAT, consented holdout calibration/liveness, physical
HP/lab camera and simultaneous physical load, school PC power loss,
CSP enforcement, and a secure design for legacy STB cross-class preview.

## 5 December 2026: dependency remediation and retained pilot backup

The dependency audit on 1fab0a78 reported 42 Pillow advisories and
additional Cryptography advisories. Pillow 13.0.0 and Cryptography
50.0.2 are now resolved in the project locks (48.0.1 was not sufficient).
scripts/export-runtime-constraints.py derives checked-in pip constraints
from the app and recognition-core locks. The production Dockerfiles
consume those constraints; quality CI checks that the exports are current.
This constrains Python runtime dependencies, not the base image digest,
wheel hashes, build tools or every native Windows installer dependency.
GitHub advisory audit 47495710365 passed all six jobs at 45dc90b7.
Local tests with the exact two updated packages: 156 passed, three
PostgreSQL skips initially; a separate disposable-PostgreSQL run
covering enrollment, crypto, restore, privacy and inference passed 89
tests with no skips. The two test counts overlap.

### Retained scheduled backup (guarded empty pilot only)

scripts/backup-web-central-pilot.sh writes an encrypted pg_dump and
verifies GPG integrity, PostgreSQL TOC and SHA256 before atomic publication.
The helper uses a private credential file and no plaintext dump on disk.
It shares the deployment lock and refuses a concurrent backup. It guards
against use on an approved capture/populated pilot and does not delete
older archives. The free-space check is a minimum before starting, not
a hard quota. Before enrollment or actual school use, replace this pilot
schedule with an approved production backup and key-custody policy;
do not treat the separate read-only count check as transactional
authorization for concurrent changes.

The user service and timer templates are in infra/deployment. On the
current Ubuntu host they were installed in ~/.config/systemd/user,
with script and GPG helper in ~/presensi-web-central/ops. Backup
destination is ~/presensi-web-central/backups (0700); credential file
~/presensi-web-central/backup-credentials/passphrase (0600) and GNUPGHOME
are local, separate from the archive directory. Credential was generated
locally without displaying it or committing it. Do not paste it in chat.

Systemd timer runs daily at 02:15 Asia/Jakarta plus up to five minutes of
random delay, Persistent=true. Host user linger is enabled; service
first run Result=success / ExecMainStatus=0. First retained archive
12,678 bytes, mode 0600. A subsequent drill used that same archive and
credential, restored into a separate network-isolated PostgreSQL and
matched revision and aggregate counts. It did not mutate the source.
This is a local pilot backup, not an offsite or actual biometric-template
recovery guarantee. The job fails on an approved/populated pilot; durable
off-host archives, independent key custody, retention and alert delivery
must be agreed before real enrollment. No automatic deletion was enabled.

Operator checks:
  systemctl --user list-timers presensi-pilot-backup.timer --all
  systemctl --user show presensi-pilot-backup.service -p Result -p ExecMainStatus
  journalctl --user -u presensi-pilot-backup.service --no-pager -n 20

The admin password policy remains minimum 12 characters. No account
credentials, production dataset, recognition thresholds or capture
approval were changed in this remediation.

## 5 December 2026: synchronized guarded pilot, telemetry and live role QA

Quality CI 47496148444 passed for 9e3551ff. The exact staged release
was deployed using the guarded upgrade script; PostgreSQL container
identity was preserved, all four containers healthy, origin protected
routes rejected unauthorized requests, 4 CPU/6 GiB caps preserved.
Capture approval remains false.

Private monitoring service/timer installed on Ubuntu with a five-minute
calendar interval, persistent timer and local journal output. First
execution Result=success, ExecMainStatus=0. New snapshot checks capture
approval, container health, OOM and memory pressure (85% heuristic;
not a calibrated SLA); missing inference metrics on an approved system
are an alert, but guarded disabled capture is not represented as an
inference failure. No external alert recipient or public metrics route
configured. Check:
  systemctl --user list-timers presensi-pilot-monitor.timer --all
  journalctl --user -u presensi-pilot-monitor.service --no-pager -n 60

### Actual YuNet/SFace runtime smoke (not recognition validation)

tests/ai-benchmark/model_runtime_smoke.py --models /models --samples 20
ran inside an isolated, no-network, read-only candidate container
(1 CPU, 768 MiB) with the existing models mounted read-only. Exact model
SHA256 and sizes matched docs/models.md. OpenCV 4.14.0; load 56.871 ms;
YuNet blank 640x480 frame P50/P95 14.399/15.050 ms; SFace constant
112x112 input feature P50/P95 22.113/23.086 ms. Feature dimension 128
and normalized; no face detected on blank input. No person, recognition
threshold, matching, liveness or attendance tested; no embeddings saved.

### Private laptop-to-Ubuntu transport rehearsal

tests/ai-benchmark/network_transport_qa.py uses pinned ephemeral TLS,
a loopback-only server, and an owner-managed SSH forward. Server was
a disposable isolated resource-capped container (0.5 CPU / 512 MiB);
no production endpoint was used. Windows client sent identical random
256 KiB payloads over warmed HTTPS/WSS, five measured requests per
station, verifying every SHA256 ACK. 145 successful measured samples
per transport. No TLS verification disabled. Temporary server/forward
and certificate files removed. Results are single-run transport-only
measurements, not Cloudflare, camera, or real inference performance.

| Stations | HTTPS p50 ms | HTTPS p95 ms | WSS p50 ms | WSS p95 ms |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 40.671 | 48.558 | 26.535 | 31.831 |
| 4 | 67.560 | 183.112 | 60.834 | 78.141 |
| 8 | 154.833 | 252.184 | 136.597 | 172.721 |
| 16 | 254.392 | 388.206 | 240.425 | 288.549 |

WSS merits further controlled application-level benchmarking; HTTPS
remains the production baseline. No WebRTC benchmark or public tunnel
transport change made.

### Live role acceptance

New Playwright roles-live-parity spec exercises all three roles against
actual Core and disposable PostgreSQL using isolated synthetic fixture
accounts. Local Windows run: 4/4 passed including previous admin smoke.
Admin could open accounts/devices; teacher could not; laborant could
open devices but not accounts. Actual authenticated /auth/me and
/accounts permissions matched UI route guards. CI seeds all three
synthetic roles with independent random ephemeral passwords. Public
accounts, actual school data, and existing admin password were not
changed. This is not authenticated public UAT or an exhaustive click
audit of all pages.

ADR-005 documents a proposed separate off-session STB preview lease
and private inference contract. Existing Edge gallery remains denied
to STB even with operator auth; regression tested. No new STB preview
feature or public biometric endpoint claimed.

Outstanding field gates: approved local holdout dataset and liveness
weights, consented physical HP/laptop/STB camera tests, physical load,
school PC reboot, real keyring/offsite recovery and public authenticated
role UAT. CSP remains Report-Only pending authenticated camera/WASM
acceptance. Do not activate capture until the field gates pass.

## 5 December 2026: rotated-key restore and baseline CSP

CI 47506147194 at 1836809d passed. A separate disposable GNU/Linux Docker
drill, scripts/test-synthetic-biometric-restore.py --image
presensi-core-api:9e3551ff, used the real PostgreSQL migrations and two
synthetic normalized vectors encrypted under distinct ephemeral AES-GCM
keys, plus one revoked record. The script created its own internal
Docker network and temporary PostgreSQL, never connected to the active
pilot database, and used an independent generated GPG passphrase.
The encrypted custom pg_dump was decrypted and verified byte-for-byte,
then restored to a dedicated clean database. The actual limited
qa_reader login ran verify_restore in read-only repeatable-read mode.
Complete keyring: 2/2 active templates decryptable and verified.
Missing or incorrect historical key: 1/2 decryptable, verification
correctly failed. Revoked record was excluded from active verification.
The drill succeeded and removed its disposable database/network and
temporary credential/archive. This proves synthetic historical-key
restore, not recovery of actual school keys or data from offsite custody.

Nginx now enforces a baseline CSP containing object-src 'none',
base-uri 'self', frame-ancestors 'none' and form-action 'self'.
The more comprehensive resource-loading policy remains Report-Only
pending authenticated camera/WASM/native companion acceptance.
Isolated origin test passed Nginx syntax, CSP on SPA/assets/API/error
responses, no-store, trusted proxy handling, private paths and rate
limiting. This is candidate configuration testing, not a claim of
full CSP enforcement or authenticated production browser acceptance.

## 5 December 2026: baseline CSP deployed and production-build E2E

CI 47506809222 passed for 4f6bd68a. Staged source archive checksum
and commit identity were verified. Core/AI sources, migrations,
dependency constraints and frontend assets compared identical with
9e3551ff; the verified runtime images were reused with the new release
tag. The guarded upgrade succeeded with no active sessions, unchanged
PostgreSQL container, all four services healthy, 4 CPU / 6 GiB, no OOM
and private DB/AI ports. The active Nginx baseline CSP is enforced.
Public Chromium from Windows at 1440x900 and 390x844: HTTP 200, HTTPS
secure, zero page errors or observed CSP violations, no horizontal
overflow, auth/me 401 with private/no-store. Full resource policy
continues in Report-Only on the public deployment.

The opt-in PRESENSI_E2E_PRODUCTION_CSP=1 runs Playwright against Vite
preview of the production build on loopback with the exact Nginx
candidate resource CSP enforced. No production URL or credentials
are used. The actual bundled MediaPipe worker and WASM loaded while
processing a synthetic canvas stream; diagnostic camera start/stop
worked, no capture API called, zero CSP violations. Targeted browser
camera and Edge preview fixture suite: 10/10 passed.

Full local production-build run: 82 passed, four live-Core cases
skipped (no local API), one enrollment transport test failed because
it imports a dev-only /src module to shorten the timeout. That test
also deliberately redirects to an ephemeral HTTP fixture, which is
not a production resource. It is retained and run explicitly in dev
mode in CI; its separate rerun passed and production mode skips only
that case. The production CSP was not weakened. CI now exercises
production-built assets and the real disposable Core role fixture,
then runs the dev-only partial-body regression separately.
No authenticated public UAT or physical camera acceptance is claimed.
A separate Windows run with actual Core and disposable PostgreSQL
then passed all four formerly skipped live cases under production CSP:
admin health/login plus real admin, teacher and laborant route/API
authorization. The disposable stack was stopped. Across the separate
runs, 87 distinct cases passed (82 production fixture + four production
live + one dev-only transport); this is not a single full CI run.
