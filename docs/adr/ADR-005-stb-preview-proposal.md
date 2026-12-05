# ADR-005 (proposal) — isolated STB identity preview

Status: PROPOSED, not implemented; operational approval required. 2026-12-05.
The existing STB gateway uses low-rate off-session camera health samples and
sends recognition bursts only for an active attendance session. Its AI
service retrieves a session-scoped gallery via Core. The Edge identity
preview endpoint returns short-lived templates to an authorized Edge agent;
it deliberately refuses STB_GATEWAY. A regression check now locks that
boundary. Do not remove this guard or invent a dummy attendance session.

## Proposed contract

- Operator explicitly chooses a registered STB in an assigned laboratory and
  starts an exclusive, purpose-scoped, short-lived preview lease. Admin
  access and laboratory assignment must be checked server-side; a device
  token alone is never sufficient. Require consent before preview.
- Preview is off-session only. Reject a preview while an attendance session
  is running; revoke on session opening, camera disablement, operator logout,
  role/assignment removal, device revocation or lease expiry.
- A gateway polls only its own desired preview lease using device auth. It
  submits bounded in-memory bursts for the separate preview purpose, without
  receiving a gallery. No idle biometric processing.
- Private AI service receives a lease-scoped gallery only from Core, limited
  to the authorized laboratory/classes, currently active consented templates,
  approved model version and a reviewed maximum size. Scope selection and
  retention policy require school approval. Do not export raw templates or
  all-school gallery to the STB or browser.
- Recheck the lease, scope, template revocation and session state after
  inference, before publishing an ephemeral result. Distinguish candidate,
  uncertain, no match, no face and unavailable. Never call attendance event
  ingestion, outbox enqueue, attendance correction or record creation.
- Authenticated operator UI reads only the scoped candidate name, student
  number and class; clear on timeout, route exit or lease change. Public
  kiosk gets neither a preview lease nor the candidate data. Audit lease
  start/stop/revoke without frames or biometric vectors.
- Keep current Edge and Web Central profiles unchanged. Do not expose a new
  biometric ingress or relax template-storage policy without the review
  specified in AGENTS.md.

## Acceptance gates

Contract tests: wrong role/lab/device, stolen/expired/revoked lease,
inactive camera, revoked template, changed roster, session opening race,
multiple tabs, wrong profile, busy/retry, payload bounds, no recording,
no template export, no frame persistence. Integration: genuine synthetic
Core/AI/gateway contract, and browser access-control and cleanup. Field:
physical STB + camera, adult volunteers with informed consent, liveness
and latency, manual fallback, network disconnect, reboot. A proposal or
mock test is not implementation or field acceptance.
