# ADR-004 (proposal) ? Browser-only central recognition

Status: ACCEPTED, guarded pilot implemented and merged in PR #11. Operational biometric approval remains pending. Original proposal date: 2026-12-03.
Scope: third mutually exclusive installation profile; the context below preserves the original proposal baseline. Existing
AI_EDGE and AI_CENTRAL code stays supported. PR #9 and its regression fixes are
separate implementation work; this proposal does not assert physical attendance
accuracy or that the central-preview gap is closed.

## Context and evidence

The repository already has Vue, FastAPI Core, PostgreSQL, a separate FastAPI AI
service and shared recognition-core. Relevant source:
- apps/web/src/views/DisplayView.vue: browser camera fallback and paired kiosk SSE.
- apps/web/src/views/EnrollmentView.vue: getUserMedia and enrollment capture.
- apps/web/src/composables/useFaceLandmarks.ts and
  apps/web/src/workers/faceLandmarker.worker.ts: local MediaPipe worker; GPU/CPU
  fallback, bounded frame handoff and visual overlays.
- apps/ai-service/src/presensi_ai_service/main.py: device-authenticated burst
  input with base64 images, max 5 frames, session validation, bounded request
  size and rate limiter. Candidate response is not a committed attendance mark.
- apps/ai-service/src/presensi_ai_service/inference.py: RecognitionRunner has
  BoundedSemaphore(1), one pipeline lock and one mutable temporal engine.
- apps/ai-service/src/presensi_ai_service/gallery_provider.py: opens a new
  httpx.AsyncClient for its Core requests; session cache is per device/session.
- apps/edge-agent/src/presensi_edge_agent/gateway.py: STB capture/burst and
  delivery to Core; off-session capture is only a health sample.
- libs/recognition-core/src/recognition_core/matching.py: reconstructs NumPy
  gallery and sorts candidates on each probe, so large gallery is not free.
- libs/recognition-core/src/recognition_core/face_selection.py: deliberate
  foreground ambiguity guard. Do not weaken it for attendance.
- apps/api/src/presensi_api/attendance_decision.py: central validation,
  recognition event idempotency, roster/session/device checks and status.
- apps/api/src/presensi_api/api/v1/routers/system_status.py: reads
  PRESENSI_LOCAL_AI_PROFILE, currently maps any value other than central to edge.
- apps/api/src/presensi_api/db/models.py: device constraints currently allow
  edge_pc/AI_EDGE or camera_gateway/STB_GATEWAY; browser is not a registry type.
- infra/deployment/compose.ai-edge.yml, compose.ai-central.yml,
  docker-compose.yml, scripts/start-local.py: installation entrypoints.

Measured on PC-MYoga, AMD Ryzen 5 5600U (6 cores/12 threads), synthetic
128-dimensional normalized embeddings, 3 templates/student; 40 warmed probes
per scale using current matcher, limit=all templates as runtime does:

| Students | Templates | p50 ms | p95 ms |
| ---: | ---: | ---: | ---: |
| 300 | 900 | 19.31 | 26.10 |
| 1000 | 3000 | 58.09 | 61.79 |
| 3000 | 9000 | 193.09 | 214.65 |

Matching only; no physical face, camera, YuNet/SFace, liveness, network, DB or
end-to-end performance measured. Existing synthetic benchmark also passed.
No throughput/accuracy guarantee for a future server.

## Decision

Name: AI_WEB_CENTRAL (configuration value web-central). Only one active
installation profile: edge / central / web-central. A single config source
is validated strictly at startup. Unknown/missing explicit production mode
is rejected, not silently mapped to AI_EDGE. Existing legacy development
defaults may migrate explicitly. Profile is global for installation, not a
per-user toggle. Inactive profile write/capture endpoints reject access.
Profile switch requires drain open sessions, revoke capture leases, stop old
agents, retain audit and data, verify config/model and restart. No simultaneous
profile operation or silent fallback to another AI profile.

One physical or virtual server can host reverse proxy/TLS, Vue static assets,
Core API, PostgreSQL and isolated AI inference processes. Do not combine
model execution with HTTP event loop or DB pool. AI service has no public
ingress. Browser uses same HTTPS origin and does not receive native device
credentials, templates, confidence rankings, or authority to write marks.
No new framework/rewrite is necessary.

## Capture and UI

Teacher/laborant signs in, chooses an authorized schedule/lab/session, opens
session if permitted, selects browser camera, grants permission, sees
readiness and fullscreen scan screen. Use the same receipt semantics and
design tokens as kiosk. A school kiosk is a logical station paired by an
authorized operator; the browser prompts for local camera once it is visible.
A read-only public display token never grants camera submission privileges.
Browser capture lease is short-lived and purpose-scoped. No camera on server
is required. Logical station ID is server-generated, not a hardware ID.
Enumerate available videoinput after permission, allow front/rear or USB
selection; handle denied/unavailable/busy/ended track and permission changes.
Use video.srcObject, muted, playsinline; stop all media tracks on logout,
lease expiry, route exit, camera switch, session close, and hidden page
as appropriate. Reacquire with explicit user action if required. Keep
a single camera owner per tab/station. No audio.

Local video preview requests 720p/24-30 FPS ideal; negotiate actual capability.
MediaPipe Face Landmarker worker is only visual guidance, with existing
overlay components and throttled updates. It never verifies identity or
sets attendance. Use requestVideoFrameCallback where available with fallback;
bounded ImageBitmap lifetime and main-thread work. Never block the displayed
video on API latency. On lower-powered devices reduce mesh FPS or use simple
box guidance without weakening server validation. Show one intended student
at a time and multiple-face ambiguity; do not identify background persons.
Make recognition opt-in, supervised and transparent. Provide manual alternative.

## Transport decision

Phase 1: local live video plus short binary HTTPS bursts via same-origin
Core capture ingress. JPEG multipart/length-delimited binary, not base64 JSON;
avoid uploading continuous raw 24-30 FPS or relaying preview video through
server. Gate requests on a stable usable target; capture fresh ordered
frames, not duplicates. Existing runner has max 5 frames; choose calibrated
sample count and cadence together (e.g. 3 agreeing samples with every-frame
sampling, or enough real frames for alternate-frame sampling). Never reduce
security thresholds to improve speed. One in-flight burst per station, only
latest usable frame/attempt retained; skip stale frames. Response returns
decision only after authoritative Core commit. SSE continues for dashboards
and kiosk updates; response to submitting browser is immediate after commit.
Use HTTP connection reuse and bounded deadlines. No automatic background
recording or disk queue of face images.

Phase 2 only if measured network/latency requirements demand it: binary WSS
with explicit credits/ACK, sequence, generation, bounded message size, deadline,
one in-flight request and latest-only buffer; reconnect cancels old generation.
Do not assume WebSocket supplies backpressure. WebRTC introduces ICE/TURN and
video decode/streaming infrastructure; useful for a separately justified
remote-view feature, not required for supervised attendance. Never mix
local video cadence with inference cadence.

Illustrative traffic (not measured): 3 frames x 50 KB = 150 KB/burst,
1 burst/sec x 10 active cameras = 1.5 MB/sec (~12 Mbps payload). A 30 FPS
50 KB/frame upload is 12 Mbps per camera, 120 Mbps at 10 cameras, before
protocol overhead. Use adaptive quality/resolution only within calibrated
bounds; throttle requests and reject overload instead of queueing stale data.

## Server and contracts (proposed, not existing endpoints)

- POST /api/v1/browser-capture/leases: authenticated session operator,
  permission and lab scope checked. Create/select browser station; bind
  actor, station, session, purpose, profile, expiry and generation.
  Kiosk activation is separately authorized; no device bearer in JS.
- POST /api/v1/browser-capture/leases/{id}/bursts: verify lease, origin,
  sequence, max length, MIME and decoded dimensions, session open, scope;
  receive fresh image frames and server-issued attempt ID.
- DELETE /api/v1/browser-capture/leases/{id}: revoke; close on session end,
  account revocation, kiosk unpair or profile switch.
- Core -> AI only on private authenticated internal channel; AI receives
  trusted scope and pinned gallery/model revision, not browser-chosen IDs.
- AI -> Core: internal result, never trusts browser student_id, timestamp,
  similarity, liveness, roster, or attendance status. Core rechecks
  session and lease after inference, applies idempotent attendance transaction.
- JSON receipt: attempt_id, station_id, session_id, server_time,
  outcome (checking / retry / recorded / already_recorded / no_match /
  session_closed / busy / unavailable), safe message; on confirmed match
  only, student number/name according to audience, original attendance_at,
  status present/late, and original receipt ID. On retry return generic
  guidance, no candidate identity or biometric data. Use server-authoritative
  receive time for browser marks; never backdate from client clock.
- A new appearance generates a new attempt; retransmission uses same attempt
  id. Unique attendance(session_id, student_id) remains final DB invariant.
  Same attempt never repeats UI notification; repeat appearance retrieves
  original time/status without mutation. Preserve audited manual correction.
- On disconnect/uncertain commit check receipt by attempt ID, not blindly
  submit again. No success UI before confirmed write.

Data model migration: new logical device_type browser_camera and profile
WEB_CAPTURE in registry or equivalent capture-source table with audit FK;
prefer extending registry for compatibility with current recognition_events
device_id FK and kiosks. Browser stations are server-created scoped identities
with retention; do not equate enumerateDevices ID with stable device identity.
Add browser_capture_leases with purpose, actor, station, session, expiry,
revoked_at, generation and hash of opaque secret. Reuse recognition events
and attendance records; no raw video columns. Avoid long-lived native token
and do not delete referenced station audit history. Check migration up/down
and API/schema/OpenAPI, generated types, UI navigation, role guards, install
scripts, health endpoint, docs and test suites consistently.

## Scaling and resource controls

Do not put a browser load on current single-slot RecognitionRunner unchanged.
Use bounded admission at ingress before decode; per station one in-flight
attempt, global worker slots with fair per-session/station scheduling, short
queue deadline, explicit busy response/retry delay and latest-only dropping.
Separate capture ingress, validation, decode and inference from DB writes.
No DB connection held during model execution. Reuse pooled internal HTTP
clients, prewarm models and galleries when session opens. Cache immutable
normalized gallery matrices keyed by session roster/model/revision and use
distinct-student top candidates (preserve margin policy, test ties and
normalization); invalidate on template revocation, session closure, config
change. Avoid copying roster per camera; separate auth grant from shared
matrix. For browser identity verification prefer selected identity / session
roster, not all-school open-ended identification. All-school operator
diagnostics, if approved, are separate, bounded, explicit and isolated.
Do not give browser or gateway full decrypted gallery when central can hold it.

Begin with independent warmed model workers (one mutable pipeline per worker),
fixed CPU/thread budget to avoid OpenCV/BLAS oversubscription, assign a track
to one worker or reset on migration. Return quality with its own result
(not mutable global last_quality from another request). Liveness, quality,
consensus and thresholds remain calibrated; reject ambiguous foreground.
Bound temporal track state, gallery bytes, decoded pixels, request bytes,
lease count, and per-user/station request rate. Measure before adding GPU,
ANN, Redis or multiple hosts. GPU is optional only after verifying compatible
model backend and cost. Prioritize attendance over preview diagnostic traffic.
Under saturation manual attendance remains available.

Capacity sizing formula: cameras x average bursts/second x measured
CPU seconds per burst / target utilization; account for CPU parallelism,
model memory, peak concurrent traffic and database/network headroom.
Starting candidate (not guaranteed): 4-8 vCPU and 8-16 GB RAM for pilot,
benchmark on actual server first; do not advertise supported device count
until validated. One server is a single point of failure; backups and
restore rehearsals, health endpoints, alerts and restart policies are needed.

## Existing AI_CENTRAL preview gap

Do not fake attendance sessions or reuse the active-session cache for preview.
STB currently only performs low-rate off-session health reads and lacks a
browser-facing live identity preview transport. A separate explicit
operator-authorized diagnostic lease and central-only inference route,
independent from attendance, would be necessary. Gateway can send bounded
frames to private AI service only while operator lease exists; Core supplies
allowed enrolled gallery to central service; avoid distributing all-school
embeddings to STB. Staff-only preview returns minimal, temporary receipt,
no attendance write. Simultaneous visible faces may be outlined; no identity
labels on bystanders or automatic multi-person attendance. Deployment tests
must cover lease revocation, disabled camera, inactive session, no-match,
multiple faces, resource contention and no attendance mutation. This is
not implemented by this ADR.

## Validation gates and proposed targets

Targets are acceptance criteria, not measurements. Baseline LAN: local preview
>=24 FPS on supported devices, responsive controls; median confirmation
<=1 s, p95 <=2 s at stated supported camera count; separate WAN target p95
<=3 s on a measured link. Measure from usable face presentation to visible
committed receipt, including capture consensus, encode, upload, admission,
decode, detect/quality/liveness/embedding/match, commit and render.
Record p50/p95/p99, dropped frames, queue age, busy ratio, memory and CPU;
run 1/5/10/20 concurrent cameras with realistic duty cycle and soak tests.
Test 30/100/300/1000/3000 synthetic gallery sizes, no real student imagery
in CI. Actual approved accuracy evaluation includes false accept/reject,
unknown person, spoof/replay, different lighting, glasses, motion,
camera/OS/browser, group ambiguity and repeated scans; calibrate and document
population-specific operating point. Chrome Android, Safari iOS, desktop
Chrome/Edge/Firefox; HTTPS, camera permissions, rotation, tab background,
switch camera, phone lock, reconnection, slow network, proxy buffering,
two tabs, closed session midflight, revoked grant, concurrent duplicates,
busy AI, invalid image and failed commit. Check no fake receipt and no
PII or images in logs. Do not claim physical lab accuracy from synthetic tests.
School approval, informed consent and parent/guardian consent where required,
retention and deletion rules, encrypted templates and manual non-biometric
alternative are deployment prerequisites. Privacy: no background monitoring,
unrestricted identity search, full roster on public display or indefinite
camera streaming.

References: MDN getUserMedia, enumerateDevices, requestVideoFrameCallback and
WebSocket backpressure documentation; Indonesia UU No. 27 Tahun 2022,
including specific data and children's data provisions. Verify school policy
and legal requirements before a real pilot.

## Implementation sequence (future work)

1. Approve ADR and threat model; separate global profile contract and migration.
2. Add browser camera source/lease and role/session authority with tests.
3. Reuse browser capture, mesh, UI and receipt components; no direct AI calls.
4. Build internal server binary ingress and idempotent receipt with fault tests.
5. Add worker pool, immutable cache, telemetry and limits; benchmark before tuning.
6. Kiosk pairing, fullscreen and teacher flow, accessibility/browser matrix.
7. Installer/profile-exclusive deployment, OpenAPI generation and full CI.
8. Synthetic and consented hardware acceptance, pilot and release decision.

No new profile runtime code is changed by this proposal.

## Second architecture review ? 2026-12-03

This addendum refines the original design, not a runtime implementation.
PR #9 passed all three CI jobs in run 47126658359 and was merged at
716ddfae7d388592f56e8c97b796f80a078eac4b. AI_CENTRAL identity preview
and approved real-person accuracy acceptance remain separate open gaps.

### Transport and perceived latency

The 120 Mbps example in the original ADR is a sequence of independent
50 KB JPEG images at 30 FPS, NOT a measured WebRTC H.264/VP8/AV1 stream.
Inter-frame video compression and congestion control can make WebRTC
more bandwidth-efficient. It is not automatically slower than HTTPS.
Do not select a transport from that illustrative comparison.

Decision: local video and worker-based visual guidance are mandatory for
all browser transports. Start with warm same-origin binary HTTPS bursts
over negotiated HTTP/2 (HTTP/3 if supported); no base64, no new TLS
connection for each frame. This is the compatibility and correctness
baseline, not a proven universally fastest transport.

Prototype A: 3-5 fresh frame binary burst, one outstanding attempt. Test
actual calibrated evidence count/cadence. Prototype B: bounded progressive
submission of fresh frames with processing overlapped with capture, using
reused HTTP connections or a credit-controlled binary WSS session.
Never allow unconstrained frame transmission or buffer growth; one active
attempt per station, small explicit frame credits, expiry, cancellation
on scope/generation change, and no success before Core commit. Transport
fallback shares the same attempt ID and receipt lookup. Do not accept
client-provided identity, score, timestamp or attendance verdict.

Prototype C (only if a measured sustained video requirement justifies it):
WebRTC video, server-side sample/decode, benchmark ICE/TURN, codec, jitter,
CPU/GPU decode and quality under loss. WebTransport has useful independent
QUIC streams/backpressure and datagrams but newly broad support in 2026,
so is optional, not required on school phones. No parallel production
capture paths. Pick A or B using identical approved input, model policy,
network and concurrent-device load. Choose B only if a material measured
p95/p99 improvement justifies state/reconnect complexity. C is not needed
for ordinary local preview or attendance confirmation.

Feedback: immediately show local camera readiness/positioning (not a
verified identity); show checking while verification/commit runs; return
committed receipt directly to originating browser, publish dashboard
changes after commit. Sequence/generation guards prevent stale overlay or
receipt. No blind automatic re-submission after uncertain commit. Session
close/revocation invalidates outstanding attempts. No video retention.

### Synthetic measurements and optimization gates

PC-MYoga, Ryzen 5 5600U. New microbenchmark: 128-D random normalized
vectors, 3 synthetic labels per group, 120 probes per scale, OpenBLAS and
OMP limited to one thread in the test process. Compare reconstructing
float64 matrix + normalization + per-group max + top-2 sort against
prebuilt float32 matrix dot + grouped max + top-2 sort.

| Vectors | Reference p95 ms | Cached p95 ms | Top-2 agreement | Matrix bytes |
| ---: | ---: | ---: | ---: | ---: |
| 900 | 13.7699 | 0.2154 | 120/120 | 460800 |
| 3000 | 41.8984 | 0.5181 | 120/120 | 1536000 |
| 9000 | 145.0072 | 1.7340 | 120/120 | 4608000 |

This is an experimental numeric kernel, not the existing matcher API or
end-to-end face recognition, not evidence that accuracy is unchanged.
Maximum absolute score difference for 9000 rows was 0.000000061. Real
threshold-near and tied cases, distinct-student semantics, version and
revision invalidation need regression/evaluation before adoption.
Prefer exact in-memory comparisons for small authorized galleries; no
ANN/vector database or new runtime required by default. Do not use an
identity prediction cache that bypasses fresh liveness/consensus.

Synthetic patterned/noisy non-face 640x480 image, OpenCV JPEG (60 repeated
encodes/decodes per quality), same PC:

| JPEG quality | Median bytes | Encode p95 ms | Decode p95 ms |
| ---: | ---: | ---: | ---: |
| 65 | 34572 | 2.140 | 3.516 |
| 80 | 56371 | 2.399 | 3.765 |
| 90 | 100611 | 3.017 | 4.518 |

Not browser-phone codec timing, not real face image size or quality proof.
For 150 KB payload, serialization alone is approximately 1.2 s at 1 Mbps,
240 ms at 5 Mbps, 120 ms at 10 Mbps (before RTT, overhead and processing).
Overlap can reduce latency but cannot remove a bandwidth floor.

Admit bounded requests before expensive decode; limit bytes, pixels, leases,
global work and per-station attempts. Warm model pool, independent mutable
pipeline state and fixed thread budget. Benchmark 1/2/4 workers with
1/2/4 threads per worker subject to hardware limits and CPU/DB headroom.
Record queue age, queue rejection, decode, inference, gallery, commit and
paint timestamps. Measure wall-clock end-to-end p95/p99 directly, not a
sum of individual percentiles. Benchmark OpenCV DNN baseline vs
ONNX Runtime/OpenVINO where model compatibility allows. GPU/Triton only
if needed after measured CPU baseline; dynamic batching only on stateless
model operations and only with bounded queue delay. Never reduce liveness
or matching policy to compensate for saturation.

No automatic identification of background people. Prefer opt-in supervised
verification against a claimed student identity where acceptable, with
authorized session roster as the maximum scope for attendance. Preview
and visual overlays are not authorization. Validate false accepts/rejects,
unknowns and spoof/replay on approved evaluation data. Include manual
attendance as an alternative. Hardware and school consent requirements
remain unchanged. All three deployment profiles stay mutually exclusive.

### Research and official technical references

- Reducto, SIGCOMM 2020 (frame filtering and accuracy tradeoff):
  https://doi.org/10.1145/3387514.3405874
- AWStream, SIGCOMM 2018 (adaptive bandwidth/quality):
  https://doi.org/10.1145/3230543.3230554
- VideoStorm, NSDI 2017 (resource/quality and lag):
  https://www.usenix.org/conference/nsdi17/technical-sessions
- Clipper, NSDI 2017 (low-latency serving and adaptive batching):
  https://www.usenix.org/conference/nsdi17/technical-sessions/presentation/crankshaw
- MDN HTTP evolution, WebSocket, WebTransport and video callbacks:
  https://developer.mozilla.org/en-US/docs/Web/HTTP/Guides/Evolution_of_HTTP
  https://developer.mozilla.org/en-US/docs/Web/API/WebSockets_API
  https://developer.mozilla.org/en-US/docs/Web/API/WebTransport_API
  https://developer.mozilla.org/en-US/docs/Web/API/HTMLVideoElement/requestVideoFrameCallback
- WebRTC signaling/ICE/TURN:
  https://webrtc.org/getting-started/peer-connections
  https://webrtc.org/getting-started/turn-server
- MediaPipe FaceLandmarker:
  https://developers.google.com/edge/api/mediapipe/js/tasks-vision.facelandmarker
- ONNX Runtime threads:
  https://onnxruntime.ai/docs/performance/tune-performance/threading.html
- OpenVINO benchmark tool:
  https://docs.openvino.ai/2026/get-started/learn-openvino/openvino-samples/benchmark-tool.html
- NVIDIA Triton scheduling:
  https://docs.nvidia.com/deeplearning/triton-inference-server/user-guide/docs/user_guide/batcher.html
- NIST FRTE identification and FATE presentation attack detection:
  https://pages.nist.gov/frvt/html/frvt1N.html
  https://pages.nist.gov/frvt/html/frvt_pad.html

Research findings guide the design; none establishes the project's actual
biometric accuracy, throughput or transport ranking. Those require a
controlled pilot and load test. No new profile runtime code changed.


## Kiosk integration follow-up

In Web Central the PIN-activated /presensi board embeds the existing browser
capture station; it no longer sends the operator to a separate capture page.
The public preview and authenticated camera preview share automatic local
camera acquisition and device selection. Visibility loss and navigation
release tracks. The existing /capture route remains a compatibility entrypoint.
A display PIN is still read-only: a server-approved active session,
authenticated scoped operator and explicit supervision consent are required
before the browser requests a capture lease. Public diagnostics never submit
frames. Identity receipts are rendered only from the confirmed server result.
Operational biometric approval and scoped, non-recording identity preview
remain separate acceptance gates.


## Global configuration and identity-only preview

Web Central shares the central recognition configuration revision and the
AI worker pool; device registration is not required. The admin/laborant
navigation hides native device management, and Web Central kiosk management
reads only laboratory PINs. The identity-preview route is separate from
attendance capture: only authenticated enrollment operators can submit a
supervised burst after global biometric approval. The gallery contains
active, model-compatible templates from active classes in the operator's
authorized scope; access, membership, revision and account validity are
rechecked before identity is disclosed. No attendance event, device, lease,
or image is written. The browser displays only confirmed results and clears
them on consent withdrawal, loss of authorization, absence or navigation.
Public unauthenticated preview remains local-only. The production approval
flag, calibration thresholds, and required liveness model are not bypassed.

A frontend-only promotion may retain a previously approved Core image.
The optional identity_preview_enabled capability fails closed when absent.
Always distinguish the served frontend artifact from the deployed Core/AI
image versions; do not claim live recognition from mocked receipt tests.


## PIN-authorized Web Central kiosk (follow-up)

The laboratory PIN activates a kiosk, not a staff login. A successful
supervised lab PIN activation issues a separate purpose-specific
web_kiosk_capture token in addition to the read-only display token.
No grant is issued by preview, ordinary display activation, or another AI
profile. A grant carries one lab, a unique activation ID, a keyed PIN
revision fingerprint and a fixed expiration. Never put it in a URL or log.
The same tab restores its activation using sessionStorage; a changed PIN,
inactive lab or expired grant requires reactivation. Rotating the read-only
display token never extends the capture grant. The kiosk opens and renews
a short-lived lease only for the unique active attendance session in its
lab and only when the deployment approval gate is enabled. It uses the
same inference, roster validation and idempotent attendance transaction
as staff capture. The grant cannot access staff routes, another grant's
leases, preview identities, or the gallery. Explicit reset exits the
camera and revokes its lease; page exit releases media tracks. Database
migration b24d9e0f5123 distinguishes staff-owned and PIN-owned leases
instead of attributing a kiosk scan to a fake staff account. PIN rotation,
session closure, expiry and revocation are rechecked before commit.
Public preview without operator authorization remains local-only.
Recognition and liveness approval remain mandatory; synthetic test
receipts do not establish actual accuracy. Apply the additive migration
only after backup and restore rehearsal in an approved maintenance
window with no active sessions. Do not downgrade a schema containing
PIN-grant leases.
