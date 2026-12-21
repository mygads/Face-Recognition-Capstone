# Security and privacy controls

This document describes implemented controls and deployment requirements for a
school attendance system that processes student biometric data. It is an
engineering control record, not a claim of legal compliance. The school must
approve the purpose, notices, consent/other lawful basis, access policy, retention
period, student/guardian rights, and incident process before using real student
data.

## Data boundaries

| Data | Storage and transfer |
| --- | --- |
| Enrollment captures and AI frames | Processed in memory. The Core API bounds the request body, configures multipart spooling above that bound to avoid temporary-file rollover, and discards captures after processing. AI Central decodes frames in bounded memory. No endpoint writes raw frames to disk. |
| Face embeddings | AES-256-GCM ciphertext in `face_templates`; key material comes from `PRESENSI_FACE_TEMPLATE_KEYS` and the active key ID from `PRESENSI_FACE_TEMPLATE_ACTIVE_KEY_ID`. Revocation and student deactivation erase ciphertext and key metadata. |
| Ordinary operator response | Pydantic DTOs contain status, model metadata, quality metadata, and duplicate warning; they never contain vectors or ciphertext. Recognition response and logs likewise omit embeddings and frame bytes. |
| Device gallery response | Decrypted normalized vectors are returned only to an active, credential-authenticated device assigned to the session laboratory. This is a service boundary, not an operator endpoint. Use TLS between the device, AI service, and Core API in deployed networks. |
| Offline edge queue | Stores idempotent recognition event metadata, not camera frames or embeddings. Device-local storage must be access-controlled and encrypted by the operating system/disk policy. |
| Device camera heartbeat | Stores capture dimensions/FPS, the requested/driver FPS, a coarse quality state, and check time. It never stores frames, face boxes, face pixel size, sharpness/brightness measurements, identity scores, or candidate names. Face-quality measurements stay in the authenticated local preview session. |
| Debug artifacts | No debug-image/artifact writer or debug-image mode is implemented. Do not add one enabled by default. The ignored `debug-artifacts/` path is reserved for future, explicitly development-only artifacts; any future writer must enforce a configurable TTL and deletion job before use. |

All model and event metadata is treated as sensitive student-linked data. No real
student or minor face data belongs in Git, tests, CI, screenshots, or benchmark
fixtures.

No cloud face-recognition SaaS: all recognition stays in `libs/recognition-core`
on lab PCs (AI_EDGE) or the private central AI service (AI_CENTRAL and
AI_WEB_CENTRAL). No biometric image,
embedding, or candidate payload is sent to any third-party recognition API. Any
SaaS proposal is a stop-and-ask architecture change per AGENTS.md.

## Access control and audit

- `ADMIN` and `LABORANT` may use enrollment and view template metadata. `TEACHER`
  and other roles are denied. Teacher UI never receives template values.
- Global student directories and class-detail rosters are ADMIN-only. Teachers
  use their scoped schedules/session snapshots, while laborants receive a
  selected class roster only through the enrollment workflow.
- Device runtime endpoints require a registered device UUID and high-entropy
  bearer credential. Credential verifiers are stored as SHA-256 hashes; a secret
  is returned once on provisioning/rotation, has an expiry, and renewal is
  audited. A human JWT cannot act as a device credential.
- Remote settings are typed and allowlisted. Only ADMIN can publish revisions;
  publication is recorded in `audit_logs`. Edge/STB sync uses each device's
  credential and returns only that device's policy. AI Central sync uses
  `PRESENSI_AI_CONFIG_SYNC_TOKEN`, which must be a high-entropy secret shared
  only between Core API and AI Central through the deployment secret store. It
  is not stored in the database, browser, or logs. Apply reports contain a
  revision and safe error code only.
- Gallery retrieval is scoped to active sessions in that device's assigned
  laboratory and to the requested model/version. Recognition event submission
  reuses the Core API attendance validation and idempotency rules.
- Enrollment, template revocation, student deactivation, and class membership
  removal write audit events. Student deactivation also revokes active templates
  and clears their encrypted vectors. Audit event state stores counts/IDs needed
  for accountability, never images, vectors, tokens, or secrets.
- Key rotation is performed with
  `python -m presensi_api.biometric_key_rotation`; keep old keys available until
  all active rows have been rotated and verified. Store production keys in a
  managed secret store and restrict access to the API workload.

Web Central uses authorized browser capture or a lab-scoped kiosk grant,
short-lived leases, a private Core-to-AI service credential and roster revision
checks. Identity preview is restricted to authorized enrollment operators and
does not record attendance. Aggregate diagnostics stay private. See
[Web Central](ai-web-central.md).

## Request protections

- `PRESENSI_API_MAX_REQUEST_BYTES` defaults to 16 MiB and is bounded by API
  configuration. Multipart parser spooling is configured to that same ceiling,
  so accepted request files stay in memory rather than rolling over to temporary
  disk files. Per-capture and aggregate enrollment limits remain in force.
- Enrollment review does not persist captures, embeddings or active templates.
  Confirmation requires the same operator, target, model state, and captures
  covered by a signed short-lived receipt. Do not include receipts or uploads
  in logs. Lookalike warnings carry no other student's identity or similarity.
- `PRESENSI_DEVICE_API_REQUESTS_PER_MINUTE` defaults to 120 per authenticated
  device. `PRESENSI_ENROLLMENT_REQUESTS_PER_MINUTE` defaults to 10 per authorized
  operator for review, confirmation and revocation together. Roster and template
  metadata share a separate read budget (`PRESENSI_ENROLLMENT_READS_PER_MINUTE`,
  default 60). Supervised identity preview has a separate per-operator budget
  (`PRESENSI_IDENTITY_PREVIEWS_PER_MINUTE`, default 12). Enrollment and identity
  preview return the remaining wait in seconds in `Retry-After` on HTTP 429.
  Login is guarded before Argon2/audit cost: at most
  `PRESENSI_AUTH_LOGIN_EMAIL_ATTEMPTS_PER_MINUTE` (default 10) attempts/minute
  per account email and `PRESENSI_AUTH_LOGIN_IP_ATTEMPTS_PER_MINUTE` (default
  120) per client IP, answering 429 + `Retry-After: 60` with no audit row (a
  flood must not bloat `audit_logs`); the 429 message is a specific Indonesian
  throttle notice, distinct from the generic credential-failure message.
  AI Central also has per-device burst limiting. Core API limits are
  process-local; deployments with multiple API replicas must enforce a shared
  rate limit at the trusted ingress/reverse proxy as well.
- The API does not enable wildcard CORS. `PRESENSI_CORS_ALLOWED_ORIGINS` accepts
  exact origins only; remote origins must use HTTPS. Leave it empty when the web
  app uses the same-origin Vite proxy. Credentialed CORS is enabled only for
  those exact origins so the HttpOnly 24-hour browser session cookie can refresh
  access tokens. The cookie is host-only, `SameSite=Lax`, `Secure` outside
  development/test, and scoped to the auth routes. Browser refresh/logout also
  require a custom request header to prevent form-based cross-site requests.
- Secrets are supplied through environment variables for local development and
  a secret manager for production. `.env` is ignored by Git; `.env.example`
  contains no actual secrets. Do not pass secrets as command-line arguments or
  include them in support logs.

## Retention and deletion

`PRESENSI_RECOGNITION_EVENT_RETENTION_DAYS` defaults to 90 days and accepts 1 to
3,650 days. The API runs the sweep automatically at startup and then every
`PRESENSI_RETENTION_SWEEP_HOURS` (default 24; `0` disables the schedule but keeps
the manual command below):

```sh
docker compose run --rm api python -m presensi_api.retention
```

Expired recognition events without a final attendance record are deleted.
Expired events referenced by an attendance record are redacted instead: the
student candidate, confidence, similarity, margin, liveness/quality metadata,
and idempotency fingerprint are removed; the event becomes `redacted`. The event
UUID and minimum session/device/time/model linkage remain so the final attendance
record's foreign key and audit trail remain valid. Attendance records and audit
logs have separate school-defined retention requirements and are not deleted by
this job. Record the approved period in the school's retention schedule and
adjust the environment setting accordingly.

Biometric retention rule: (a) raw images are never stored by default; (b) face
template ciphertext retention follows the school-approved schedule, and
revocation/deactivation erases the ciphertext plus key metadata; (c) field-test
templates use a short approved retention window, then are revoked with cleanup
counts verified; (d) the recognition-event sweep
(`PRESENSI_RECOGNITION_EVENT_RETENTION_DAYS`, default 90) redacts linked events
and deletes unlinked ones — attendance and audit records keep their separate
school-defined retention and are never deleted by that job.

There are currently no debug image artifacts to expire. If that changes, do not
store them for production use; require an explicit development-only switch, a
configured short retention window, automatic cleanup, and a test proving cleanup
before enabling the feature.

The retention sweep writes an audit record containing only the configured age
and deleted/redacted counts. It does not log individual student IDs or event
payloads.

## HTTPS and reverse proxy deployment

Docker Compose is for development and binds the API to loopback. In production:

1. Terminate HTTPS at a maintained reverse proxy or ingress; use modern TLS
   settings and enable HSTS there. Do not publish the API or AI service directly
   to the public Internet.
2. Use TLS for edge-to-AI and AI-to-Core API traffic, including the device bearer
   credential and gallery vectors. Prefer mutual TLS or a private authenticated
   network in addition to application credentials.
3. Allow only the proxy/ingress to reach the application ports. Configure its
   host allowlist, body-size cap, request-rate limits, and trusted forwarded
   headers. Do not trust `X-Forwarded-*` headers from arbitrary clients.
4. Configure the exact HTTPS web origins in `PRESENSI_CORS_ALLOWED_ORIGINS`.
   CORS is a browser policy, not an authentication or network firewall.
5. Disable request-body/header logging at the proxy, API gateway, and observability
   stack. Redact `Authorization`, cookies, upload bodies, base64 image data, and
   query/header values that may contain credentials. Keep application logs at
   metadata level only.
   Restrict the AI service `/metrics` route to the trusted operations network;
   it reports aggregate host/process utilization. Keep
   `PRESENSI_AI_BENCHMARK_TIMING_ENABLED=false` except during a controlled
   benchmark, then disable it and restart the service. Deny `/docs`, `/redoc`,
   `/openapi.json`, and `/metrics` at the public proxy for all public vhosts;
   expose AI `/metrics` only to the approved monitoring allowlist on the
   private network (see the `ai-central-stb.md` snippet).
6. Keep PostgreSQL private, encrypted at rest, backed up under the same access
   policy, and test encrypted-template key recovery before production.

## School policy and operational review

Before a live pilot, the school must document and approve who may enroll/revoke,
how identity is confirmed, notice and consent or another valid basis for minors,
manual attendance fallback, correction/appeal handling, retention for attendance
and audit records, access reviews, and incident response. A revoked/deactivated
template may remain in an already-issued device or AI in-memory cache until that
cache expires; the current gallery/session cache is capped by its configured
maximum age and session end. Production operators should configure a short
maximum age appropriate to the session and treat device/cache revocation as a
separate operational control.

This repository's tests use synthetic records and do not establish biometric
accuracy, liveness effectiveness, security certification, or legal compliance.
