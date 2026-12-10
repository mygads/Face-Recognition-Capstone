# Central AI Service

FastAPI inference service for `AI_CENTRAL` (native STB gateway) and
`AI_WEB_CENTRAL` (browser capture via Core API). Both use the shared
`libs/recognition-core` pipeline and transient frames. Only Core API validates
session/roster rules and records attendance.

The device-authenticated burst protocol below applies to the STB profile.
For Web Central, see the [operator and deployment guide](../../docs/ai-web-central.md).
Web Central has a separate private Core-to-AI transport and requires liveness.

## Development setup

From the repository root:

```bash
python -m pip install -r requirements-dev.txt
python -m uvicorn presensi_ai_service.main:app --reload --port 8001
```

Or start it with the central profile in Compose:

```bash
python scripts/dev.py dev-up --central
```

The Compose binding defaults to loopback. For an authorized LAN test, set
`AI_SERVICE_BIND_ADDRESS` to the central host's lab-network address and configure
the matching firewall rule. Use TLS or a trusted TLS-terminating proxy in a
shared environment; the local Compose profile is for development.

## Device authentication and request limits (STB)

Recognition requires both `X-Device-ID` and an `Authorization: Bearer <token>`
header. `PRESENSI_AI_DEVICE_TOKENS` is a JSON object mapping device UUIDs to
random URL-safe tokens of at least 32 characters. Keep it in the ignored local
`.env` or a deployment secret store. Tokens are compared in constant time and
are never logged. Unknown devices and invalid tokens receive the same 401 error.

`POST /api/v1/recognition/sessions/{session_id}/bursts` accepts 1–5 chronological
frames with JPEG, PNG, or WebP media type. Request and per-frame encoded sizes,
decoded pixel dimensions, and device request rate are bounded. Pillow verifies
the image stream and size before decoding; frames are held only in memory and
never written to disk. Animated images and mismatched/corrupt media are rejected.
Errors use an `{ "error": { "code", "message" } }` envelope. Validation errors
do not echo the rejected image payload.

Responses contain the track decision, an accepted candidate UUID plus confidence
and margin when available, reason code, observation count, model version, and
optional liveness score. They never contain raw frames or embeddings. The service
does not create attendance records; the edge device forwards an event to
`apps/api` for final policy validation.

## Model configuration

Install the shared package and inference dependencies (already included by
`requirements-dev.txt` and the central Compose profile):

```bash
python -m pip install -e "libs/recognition-core[opencv]"
python -m pip install -e "apps/ai-service[inference]"
```

Provision YuNet and SFace weights locally and set:

```text
PRESENSI_AI_YUNET_MODEL_PATH=/models/face_detection_yunet_2023mar.onnx
PRESENSI_AI_SFACE_MODEL_PATH=/models/face_recognition_sface_2021dec.onnx
PRESENSI_AI_MODEL_VERSION=school-provisioned-version
PRESENSI_AI_CORE_API_BASE_URL=https://core-api.example.edu
PRESENSI_AI_CONFIG_SYNC_TOKEN=<same secret as Core API>
```

The service does not download pretrained models at startup. The local setup
script can download checksum-pinned files explicitly and fill the central model
paths. Configure its Core API URL and `PRESENSI_AI_CONFIG_SYNC_TOKEN`; set the
same high-entropy token in Core API. Admins publish quality and calibrated
recognition thresholds from **AI & kamera**. If policy thresholds are blank or
have not yet synchronized, the AI service stays degraded without a recognizer.
Thresholds have no preset acceptance values. Model provenance and deployment
license notes are in [`docs/models.md`](../../docs/models.md).
Compose mounts the ignored local `models/weights` folder read-only at `/models`;
for a native run, set model paths to files on the host instead.

For the STB protocol, liveness is disabled unless explicitly configured.
Web Central requires enabled and required liveness before recognition. Enabling it requires a local
model path, version, and calibrated score. The `anti-spoof-mn3` candidate noted
in `docs/models.md` is not cleared for operational attendance until its dataset
and weight licensing are reviewed; do not use it as an automatic production
default. Apply supervised session/physical controls while no cleared liveness
model is configured.

## Session gallery cache (STB)

The service keeps active session roster templates in `SessionGalleryCache`, in
memory only. Snapshots are scoped by device and session, must match the running
model version, and expire at the earliest of server expiry, session end, or the
configured maximum cache age. `DELETE /api/v1/recognition/sessions/{session_id}/cache`
lets the authenticated device invalidate its local snapshot and temporal track
state when a session closes. Expiry also removes cached data; process restart
clears all cache entries.

The production `CoreApiGalleryProvider` validates the device credential, fetches
the active device-scoped session gallery, and adapts its normalized vectors into
the shared recognition-core domain. Core API encrypts vectors at rest and
releases them only for the active session/model version. AI Central does not
write raw frames or persist templates; the cache is memory-only and expires at
the server-provided age/session deadline. A validated device/session credential
can continue against the already-loaded gallery during a Core API outage until
that same bounded deadline. A restart clears both gallery and validation state,
so the service fails closed until Core API becomes reachable.

Do not add a public gallery-upload route. Provision the device credential
through the Core API and configure its protected token file on the edge agent.

## Web Central service boundary

Browser requests go to Core, not directly to AI. Core checks operator or
kiosk grant, roster revision and lease before private inference. The private
worker pool checks model/configuration readiness, mandatory liveness and
multi-frame consensus. Its operational monitor reports aggregate rejection
categories and stage latency, not participant identities or images.
See the [Web Central guide](../../docs/ai-web-central.md#troubleshooting-dan-monitoring).

## Health and metrics

- `GET /health` reports process health.
- `GET /metrics` returns in-memory recognition request/error/timeout counters and
  p50/p95 end-to-end burst latency, AI process CPU/RSS, and sampled host CPU/RAM.
  The sample window is bounded and contains no device, student, image, or
  embedding labels. Restrict `/metrics` to the trusted operations/benchmark
  network at the reverse proxy.

Set `PRESENSI_AI_BENCHMARK_TIMING_ENABLED=true` only for a controlled benchmark.
When a trusted device opts in with `X-Benchmark-Timing: true`, the response adds
`X-Recognition-Stage-Timings-Ms` with aggregate per-burst pipeline stage times.
The setting defaults to false and should be turned off after the run. Stage
names and durations do not include images, templates, or student identifiers.

Web Central uses its separate private `/internal/web-capture/metrics` endpoint.
Use the read-only [monitor script](../../scripts/monitor-web-central.py) on the
authorized server; do not publish the endpoint. Metrics reset when the process restarts. They are operational indicators, not a
substitute for the offline evaluation harness or a hardware throughput test.

## Verification

```bash
python -m pytest apps/ai-service/tests -q
python -m ruff check apps/ai-service libs/recognition-core apps/edge-agent
python -m mypy
```

The request tests use a generated synthetic image and fake recognition-core
stages. Hardware/model and trusted-LAN integration still require local testing.
