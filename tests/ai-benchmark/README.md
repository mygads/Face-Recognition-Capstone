# AI verification benchmark

This local harness evaluates YuNet/SFace as a one-to-one face verification
baseline. It reads a CSV manifest with `path`, `person_id`, and `condition`,
computes every unordered image pair, and reports genuine (same `person_id`) and
impostor (different `person_id`) cosine similarities.

## Data and privacy

Images and model weights are not included. Store evaluation images only in a
locally authorized dataset directory such as `tests/ai-benchmark/datasets/`;
that directory, model assets, and reports are ignored by Git. Use lawfully
collected data and follow the repository's face-data rules. Never use student or
minor photographs in cloud CI. Reports omit image paths and person IDs. They do
include condition labels and aggregate counts; treat reports and pair-score CSVs
as sensitive evaluation artifacts and keep them local.

`example-manifest.csv` is synthetic metadata only. Its image paths are
placeholders and must be replaced with local images before running the harness.
Paths in the manifest are resolved relative to the manifest file. Each image must
contain exactly one detectable face; a bad row fails the run rather than silently
changing the pair denominators.

## Install and run

The repository development requirements already install the recognition core
with its optional OpenCV dependencies. Model paths are explicit; the harness never
downloads model files.

PowerShell:

```powershell
python tests/ai-benchmark/ai_benchmark.py `
  --manifest tests/ai-benchmark/example-manifest.csv `
  --yunet-model C:/local/models/face_detection_yunet_2023mar.onnx `
  --sface-model C:/local/models/face_recognition_sface_2021dec.onnx `
  --threshold-min -1 --threshold-max 1 --threshold-steps 201 `
  --max-fmr 0.001 `
  --json-out tests/ai-benchmark/reports/baseline.json `
  --csv-out tests/ai-benchmark/reports/thresholds.csv `
  --pair-csv-out tests/ai-benchmark/reports/pairs.csv `
  --plot-out tests/ai-benchmark/reports/distributions.png
```

Linux:

```bash
python3 tests/ai-benchmark/ai_benchmark.py \
  --manifest tests/ai-benchmark/example-manifest.csv \
  --yunet-model /local/models/face_detection_yunet_2023mar.onnx \
  --sface-model /local/models/face_recognition_sface_2021dec.onnx \
  --threshold-min -1 --threshold-max 1 --threshold-steps 201 \
  --max-fmr 0.001 \
  --json-out tests/ai-benchmark/reports/baseline.json \
  --csv-out tests/ai-benchmark/reports/thresholds.csv \
  --pair-csv-out tests/ai-benchmark/reports/pairs.csv \
  --plot-out tests/ai-benchmark/reports/distributions.png
```

The example command is reproducible when the manifest, image bytes, model files,
OpenCV version, and arguments are held fixed. Score metrics are deterministic;
latency measurements vary with hardware and system load. To skip plotting, omit
`--plot-out`. Plotting requires `python -m pip install matplotlib`.

## Metrics and threshold review

For this pairwise verification protocol, a pair is accepted when
`cosine_similarity >= threshold`:

- FAR and FMR are aliases here: impostor pairs accepted divided by all impostor
  pairs.
- FRR and FNMR are aliases here: genuine pairs rejected divided by all genuine
  pairs.
- The report contains rates and support counts at each threshold, genuine and
  impostor score distributions, histogram bins, and condition-pair strata.
- `--max-fmr` marks thresholds that meet the supplied low-FMR constraint. It does
  not select a threshold or optimize total accuracy. Review false-accept counts,
  pair denominators, FRR, and the cost of errors before considering a candidate.

The benchmark's measured baseline stages are image read, YuNet detection, SFace
alignment, SFace embedding, cosine comparison, and total per-image inference.
Quality, liveness, temporal tracking, and attendance policy are not exercised, so
these timings are not end-to-end attendance latency.

Threshold candidates must be validated on a separate, representative holdout set.
A zero observed FMR is not proof of zero operational false acceptance, especially
when the impostor-pair count is small. This report does not establish a production
threshold or demographic performance claim.

## Tests

The harness tests use deterministic in-memory embeddings and generated metadata;
they contain no face images or pretrained weights:

```bash
python -m pytest tests/ai-benchmark -q
python -m ruff check tests/ai-benchmark
python -m mypy tests/ai-benchmark
```

## Benchmark sign-off

Copy this block into the run report. Reports stay local per the privacy rules
above.

- Evaluator name/signature + date:
- Reviewer name/signature + date:
- Model names/versions + SHA-256:
- Manifest / run ID:
- Threshold candidate + FMR/FRR summary:
- Holdout validation statement: a separate holdout validation is required
  before any production threshold; this run alone does not clear one.

## Menerapkan hasil (kalibrasi lokal → env produksi)

Benchmark ini tidak menetapkan threshold produksi. Setelah kandidat
tervalidasi pada holdout set terpisah (lihat "Benchmark sign-off"), terapkan
dengan variabel lingkungan berikut. Tanpa keduanya diset, inferensi lokal
nonaktif (fail-closed) — AI service mencatat peringatan dan menolak
menilai, sehingga tidak ada auto-accept yang terjadi:

| Hasil benchmark | Variabel lingkungan |
|---|---|
| Kandidat ambang kemiripan top-1 (skor cosine SFace) | `PRESENSI_AI_MIN_TOP1_SIMILARITY` |
| Kandidat margin top-1 lawan top-2 (selisih cosine) | `PRESENSI_AI_MIN_TOP1_TOP2_MARGIN` |
| Titik operasi detektor YuNet (skor + NMS) | `PRESENSI_AI_YUNET_SCORE_THRESHOLD`, `PRESENSI_AI_YUNET_NMS_THRESHOLD` |

Keduanya (`..._SIMILARITY` dan `..._MARGIN`) wajib diisi berpasangan;
mengisi salah satunya saja sama dengan tidak mengisi (tetap fail-closed).

Knob konsensus (`PRESENSI_AI_MINIMUM_AGREEING_FRAMES`,
`PRESENSI_AI_SAMPLE_EVERY_N_FRAMES`, `PRESENSI_AI_BEST_FRAME_COUNT`,
`PRESENSI_AI_MAX_HISTORY_FRAMES`, `PRESENSI_AI_MAX_FRAMES`) wajib memenuhi
`ceil(MAX_FRAMES / SAMPLE_EVERY_N_FRAMES) >= MINIMUM_AGREEING_FRAMES` —
tiap burst memakai track id baru sehingga konsensus harus tercapai dalam
satu burst; kombinasi yang tak tercapai ditolak saat startup, bukan macet
diam-diam dalam status "collecting". Profil default (5/1 → 5 dievaluasi
untuk 3 yang disyaratkan) sudah benar untuk `burst_frame_count: 3`.
Nilai literatur/internet — termasuk baseline SFace 1:1 LFW ≈ 0,363 —
hanya titik awal, bukan nilai final; ambang produksi 1:N harus berasal dari
benchmark lokal pada fixture yang disetujui. Contoh (ganti dengan hasil
kalibrasi lokal Anda):

```bash
export PRESENSI_AI_MIN_TOP1_SIMILARITY=0.65
export PRESENSI_AI_MIN_TOP1_TOP2_MARGIN=0.20
```

## Offline 1:N roster evaluation (AI Edge)

The pairwise report above does not estimate kiosk identification errors. For
a fixed roster, run `roster_benchmark.py` with a separate CSV containing
`path,person_id,condition,role`. Use pseudonymous labels and a distinct
capture for each row, not adjacent frames reused from one burst:

- `gallery`: two or more roster identities, possibly multiple templates each.
- `genuine`: separate held-out images covering each gallery identity.
- `unknown`: held-out identities absent from the roster entirely.
- `condition`: one of `normal`, `low_light`, `backlight`, `distance`, `pose`,
  `occlusion`, `multiple_faces`, or `other`.

Use only local synthetic or institution-authorized data. Exact duplicate
image bytes under different filenames are refused. This does not detect
re-encoded crops, mislabeled persons, or the same capture burst. Keep a
different evaluation set from the one used to choose thresholds; do not tune
on the held-out results. Example command from the repository root:

```bash
python tests/ai-benchmark/roster_benchmark.py \
  --manifest /local/pilot/roster-holdout.csv \
  --yunet-model /local/models/face_detection_yunet_2023mar.onnx \
  --sface-model /local/models/face_recognition_sface_2021dec.onnx \
  --top1-threshold 0.70 --margin 0.12   > tests/ai-benchmark/reports/roster-holdout.json
```

Create the reports directory first if needed. The two numeric arguments above
are illustrative, not defaults or rollout recommendations. The tool reuses
the cosine matcher and compares the best template for each **distinct**
identity; it deliberately requires a positive raw margin to reject ties.
A gallery extraction failure invalidates the run instead of shrinking the
roster. Probe extraction failures are counted separately. The JSON includes
counts, FPIR (accepted unknown / unknown probes) and FNIR (genuine probe
without the correct accepted top match / genuine probes), among scoreable
probes and across all attempts. Wrong-person accepts among genuine probes are
counted separately and also contribute to FNIR. An empty denominator yields
null, not zero. Conditions, model/manifest hashes, OpenCV version and p95
are reported; file paths, names, embeddings and images are not.

This single-image diagnostic does not emulate live quality gates, tracking,
multi-frame consensus, liveness, network or PostgreSQL. Its p95 excludes
physical camera/capture and kiosk feedback. Use the actual pilot gates before
enabling automatic attendance. See
[NIST FRTE 1:N metrics](https://pages.nist.gov/frvt/html/frvt1N.html).


## Capacity benchmark (no personal data)

capacity_benchmark.py uses the actual installed YuNet, SFace and MN3 adapters
with deterministic non-person random pixels, JPEG decode and a synthetic
exact gallery of 40/500/6000 templates. It forces the expensive crop
liveness/embedding stages even when the detector finds no face; it never
makes an attendance or identity decision. It reports aggregate per-stage
P95 and throughput for 1, 2, 4, 8 and 16 submitted bursts. Queue time here is
executor backlog, not the application's bounded admission queue. No real
images, embeddings or identifiers are written.

Run locally with the verified evaluation models:
python tests/ai-benchmark/capacity_benchmark.py --models models/weights --workers 2 --rounds 3 --gallery-size 6000

Repeat under the same resource cap and workload with --workers 3. Use
network-disabled Docker and readonly models for an isolated run. Do not use
this result to derive recognition or liveness thresholds. For operational
1:N accuracy use roster_benchmark.py and separately validate a representative
holdout set; for liveness use liveness_benchmark.py and a consented manifest
with disjoint calibration/holdout subjects. Include normal, low-light,
backlight, pose, distance and occlusion conditions. Report FPIR/FNIR,
unscored/quality failures, APCER/BPCER, support counts, and model hashes;
never tune a threshold using holdout or school production data.

## HTTP admission rehearsal

`http_admission_benchmark.py` exercises a real private AI Service over loopback
HTTP in a disposable network-disabled Docker container with read-only evaluation
models. It never connects to Core, PostgreSQL, a school roster, or a camera.
It creates five synthetic non-person JPEG frames and 6000 synthetic unit vectors
(no identity data), requires rejection without a returned identity, and verifies
authorization, malformed burst rejection, missing gallery, cold cache, and
bounded busy retry at 1, 2, 4, 8 and 16 simultaneous simulated stations.
The service loads the actual models; because inputs contain no human face,
liveness/embedding stages are not guaranteed to execute. For their isolated
compute cost use capacity_benchmark.py.

Example from PowerShell on the Docker build workstation:

    $models = (Resolve-Path models/weights).Path
    $bench = (Resolve-Path tests/ai-benchmark/http_admission_benchmark.py).Path
    docker run --rm --network none --cpus 2.5 --memory 3g --memory-swap 3g -e OPENBLAS_NUM_THREADS=1 -e OMP_NUM_THREADS=1 -e PRESENSI_ORT_INTRA_OP_THREADS=1 --mount "type=bind,source=$models,target=/models,readonly" --mount "type=bind,source=$bench,target=/http_admission_benchmark.py,readonly" --entrypoint python presensi-central-ai:db25d15c /http_admission_benchmark.py --models /models --workers 2

Repeat with --workers 3. The model thresholds inside this harness are synthetic
rejection fixtures, never production calibration. Do not configure the real
application from these settings. Record both cold-cache time and final
P95 with retry; first-response P95 includes busy replies and is not final
attendance latency. This benchmark cannot establish capacity for 16 physical
cameras, TLS/network latency, full attendance success, or biometric accuracy.
