# Lesson 581: Release Evidence Must Measure the Contract That Still Exists

## Navigation Aid & Quick Reference

- **Domain**: Release evidence, DR drills, Prometheus `/metrics` scraping, ADR-014 alignment.
- **Relevant Issue**: #581 (S20-P1 — production/staging release evidence soak), governed by [ADR-014](../ADR-014-perception-honesty-reset.md).
- **Key Files**:
  - `docs/ADR-014-perception-honesty-reset.md` (§2 one runtime, §3 serving contract, §4 evidence gate)
  - `services/cv-engine/server.py` (`POST /predict` v2, `schema_version: 2`)
  - `services/go-server/internal/metrics/handler.go` (`DefaultAllowedCIDRs`, `METRICS_ALLOWED_CIDRS`)
  - `tools/dr/failover_drill.sh`, `docs/ops/grafana/README.md`
- **Core Invariants**:
  - An acceptance criterion that names a deleted script is unexecutable, not "pending".
  - `/metrics` defaults do **not** cover the Tailscale CGNAT range (RFC 6598) `<tailnet-cgnat-cidr>`; a tailnet scraper gets `403` in production.
  - A loopback run proves the mechanism locally; it is never staging/tailnet release evidence.
  - A registered metric is not a living metric: three dashboard panels stay at zero because Litestream was removed and two gauges are never set.
  - No monitoring stack on the host being measured: 0.5–1 GB RAM + I/O on a 5400 RPM disk running daily SQLite `VACUUM INTO` is unacceptable risk.
  - Evidence tiers must not substitute for each other; local loopback output belongs in a run log, not in `docs/reports/` as live evidence.

---

## 1. Context

Issue #581 was written before ADR-014. Its second acceptance criterion required an
"authentic INT8 edge soak + 60-camera stress telemetry" produced by
`tools/cv/deploy_edge_int8.py` and `tools/eval/benchmark_int8_stress.py`. ADR-014 §2.1
removed OpenVINO, CUDA, INT8 and the edge compose path from the serving contract, and
commit `20a97c4` deleted those tools along with `docker-compose.cv-edge.yml`.

The evidence plan therefore measured three things that no longer existed in the form it
assumed. A gate cannot pass by being stricter; it passes by measuring the contract that
actually ships.

---

## 2. Root Cause: Three Independent Drifts

1. **Retired runtime.** The INT8 soak targeted a quantisation path that was deleted.
   Re-running it is impossible; re-adding it would resurrect the exact layer ADR-014
   removed. The only CPU serving contract left is ONNX Runtime CPU behind
   `POST /predict` v2 (`schema_version: 2`, `status`, `traffic_severity`,
   `vehicle_counts`, `quality`, `X-CV-Reject-Reason`).

2. **Scrape-path blindness.** `internal/metrics.DefaultAllowedCIDRs` is
   `127.0.0.0/8`, `::1/128`, `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`.
   Staging nodes talk over Tailscale, whose addresses are CGNAT `<tailnet-cgnat-cidr>`, so
   a scraper on another node is rejected in `production` even though it is demonstrably on
   the private network. The dashboard and scrape documentation were written before the
   transport was reconciled; the address family was never checked.

3. **Evidence-tier confusion.** A local operator can prove the drill, the endpoint and
   the dashboard render on loopback. They cannot manufacture tailnet scrape data or a
   multi-hour soak on staging hardware. Mixing the two in one acceptance criterion
   invites a synthetic payload that `tools/ci/check_evidence_integrity.py` must then
   reject.

---

## 3. Resolution

- **Re-scope the soak to the surviving contract.** Evidence now exercises ONNX Runtime
  CPU `POST /predict` v2 only: schema version, `status`, `quality` flags, reject-reason
  header on shed/policy refusal, and the `UNKNOWN`-not-`CLEAR` guarantee from ADR-014 §2.4.
  No INT8, OpenVINO, CUDA or edge compose artifact may be reintroduced to satisfy an old
  wording; the wording is superseded.

- **Make the transport explicit for `/metrics`.** Where the scraper is not on a Docker
  bridge or RFC 1918 subnet, set
  `METRICS_ALLOWED_CIDRS=<existing-cidrs>,<tailnet-cgnat-cidr>` on `warded-backend`. When a
  reverse proxy fronts the backend, its address must also be in `TRUSTED_PROXIES`,
  otherwise Gin's `ClientIP()` reports the proxy and the CIDR check tests the wrong hop.

- **Split the evidence tiers.** Local live verification (drill, unit/integration suites,
  loopback `/metrics`, dashboard JSON parity) is reproducible on any workstation and is
  reported as such. Tailscale/staging evidence — real scrape samples, soak windows,
  canary promotion — is an **operator handoff**: the local run ships the exact commands
  and expected outputs, and the operator returns the captured artifacts for
  `check_evidence_integrity.py`. Neither tier is allowed to stand in for the other.

- **Dashboard parity is not a release gate.** The dashboard JSON remains as an optional
  template for off-host use. Three of its eight panels reference dead metrics
  (`warded_litestream_lag_seconds` — Litestream removed; `warded_ingest_queue_depth` —
  never populated; `warded_cv_inference_latency_ms` — gauge registered but never set).
  Six operational metrics are missing entirely. The probe
  `tools/ops/verify_release_readiness.py` was updated to check: backend `/metrics`
  non-empty, CV `/healthz` and `model_loaded`, success ratio (default ≥ 0.95), p95 over
  successful responses, and a non-loopback guard for staging.

---

## 4. Empirical Verification (this branch)

| Check | Observation |
|---|---|
| `bash tools/dr/failover_drill.sh --report-json /tmp/dr_581.json` | `status=pass`, `sqlite_integrity=ok`, `primary_counts == secondary_counts == {verdicts: 51, push_subscriptions: 10}`, `zero_data_loss=true`, `redis_status=skipped` |
| `python3 -m unittest tools/dr/test_failover_drill.py` | `Ran 1 test` — `OK` |
| `go test -race ./...` (services/go-server) | 27 packages `ok`, 4 without test files, 0 `FAIL`, exit 0 |
| `npm test` (apps/web) | `tests 443`, `pass 443`, `fail 0`, 90 suites |
| Production `/metrics` with a CGNAT client `RemoteAddr=<tailnet-peer-ip>` | defaults → `403`; defaults plus `<tailnet-cgnat-cidr>` → `200`; loopback → `200` (throwaway in-package probe, deleted after the run) |

---

## 5. Guardrails

- Reviewing a release-evidence issue: `grep` every referenced path. A missing script is a
  design decision to reconcile with the governing ADR, not a flaky test to retry.
- Any metric-observability change must state the scrape source address family, not just
  the target hostname.
- Evidence artifacts must still satisfy `tools/ci/check_evidence_integrity.py`
  (`fit_source == 'live_history'`, `generated_at >= window.end`, genuine captures). Local
  loopback output belongs in a run log, never in `docs/reports/` as live evidence.
- Rollback for a false alarm stays cheap: removing a camera from the allowlist returns it
  to `UNKNOWN`, and revoking the extra CIDR returns `/metrics` to loopback-only.
- Presence ≠ liveness: a metric registered in code but never updated is a dead metric.
  Do not use dashboard panel count as a health signal.

---

## 6. Non-Goals

- This lesson does not choose a new detector, change the P4 gate, or claim the gate passed.
- It does not add `<tailnet-cgnat-cidr>` to `DefaultAllowedCIDRs`: tailnet exposure stays an
  explicit deployment decision, not a built-in default.
- It does not reintroduce Litestream, INT8, OpenVINO, or edge compose to satisfy old
  acceptance criteria.

---

## 7. A Runbook Is Code: Verify It Against the Manifest, Not From Memory

A second audit of Track 2 before handing it to the operator found six defects that
would have failed inside the soak window rather than on paper. All of them were
visible by reading the deployment manifest and the handler, and none needed staging
access to catch:

1. **The probe could not reach the backend at all.** `docker-compose.stg.yml`
   publishes no host port, so `http://warded-backend:3000` resolves only inside the
   Docker network. The runbook ran the probe in the host shell. Fix: run it as
   `docker run --network "$NET" python:3.11-slim`, with `$NET` read from the running
   container because the network is `${DOCKER_NETWORK:-core-network}`.
2. **The CV engine was unreachable across hosts by default.**
   `docker-compose.cv.yml` binds `${CV_BIND_ADDR:-127.0.0.1}:8000:8000`; without an
   explicit tailnet bind, a cross-host soak can never connect.
3. **An unconditional token requirement.** `/metrics` is gated only when
   `APP_ENV=production` (`metrics.Handler.isClientAuthorized`), and the compose default
   is `staging`. Asking the operator for a bearer token that does nothing is how a
   harmless misconfiguration gets pasted into a ticket. The same fact cuts the other
   way: never route `/metrics` through the public ingress.
4. **A restore step with no download step.** `sqlite3 /restore/camera-view.db`
   referenced a path nothing created, while the backup sidecar deletes its local
   archive after upload. Fix: `rclone copyto` back into the sidecar's `/backup`
   volume, then `docker cp`, with the bucket read from `BACKUP_BUCKET_NAME`.
5. **A gate that could never pass.** Runbook B said all three strict commands must
   exit 0, then admitted `--verify-all --strict` re-judges grandfathered Sprint 10
   artifacts (measured: 16 violations, exit 1). Fix: per-file `--strict` is the gate;
   the all-artifacts run is compared against its pre-window count.
6. **Undocumented false-failure modes.** The probe counts `status: degraded`/`shed`
   against its 0.95 ratio, so a blurred stored frame or a shed queue looks like a
   broken deployment. Fix: a troubleshooting table keyed on `reject_reason_counts`.

**Rule**: before assigning a runbook to an operator, execute its reachability and
restore paths against the actual compose file and handler code, and assert that every
command can succeed in the environment described. "The steps look right" is not
verification, and an operator window is the most expensive place to discover it.

---

## 8. Live Staging Drift Audit (2026-12-15)

A read-only live audit of `<staging-host>` and `<cv-engine-host>` before the Track 2 soak
found that the deployment did not match the manifests/runbook in several places. None of
these may be waived by hand-editing evidence; each is a pre-window defect to fix or
document.

- **CV engine**: the live container is `warded-model` on `<cv-engine-host>`,
  image `9daf0e57` (PR #612), mounted model `/opt/cv/models-640/yolov8n_640.onnx`,
  `CV_INFERENCE_CONCURRENCY=1`, bind `0.0.0.0:8000`; it predates `camera_policy_status`
  and `docker-compose.cv.yml` (`warded-cv-engine`, external `core-network`,
  `/home/ubuntu/cv-engine`) is not used on the guest.
- **Latency**: with `CV_INFERENCE_CONCURRENCY=1`, a 30-request concurrency-10 run from
  the workstation gave 29x200 + 1x429, ratio 0.967, p95 660.8 ms (gate fails);
  concurrency-2 gave p95 260.6 ms. After redeploying the current image with
  `CV_INFERENCE_CONCURRENCY=4` on the 4-vCPU guest, repeated 30-request probes from
  `<staging-host>` still varied widely at concurrency 10 (p95 ~170-600 ms), while
  concurrency 2 passed repeatedly with p95 89-141 ms. The soak therefore runs at the
  measured stable level (concurrency 2, 30 requests) and records that capacity instead of
  claiming 10-way concurrency.
- **Public `/metrics`**: `https://warded.529studio.site/metrics` returns `200 text/html`
  (frontend SPA catch-all) because the tunnel routes only
  `^/(api|ws|health|swagger)(/|$)` to the backend; backend `/metrics` is not public.
  Evidence must record status, content type, and zero `warded_` lines instead of
  requiring 403/404.
- **Host tooling**: `sqlite3` was absent on `<staging-host>`, so Runbook A §5 and
  `tools/dr/failover_drill.sh` failed on the host as written; install it or use
  container execution.
- **Backup**: the latest `warded-20261215.sqlite3.gz` was uploaded at 03:21:34
  (03:15 start, ~6.5 min); the host disk is a Samsung 870 EVO SSD (not 5400 RPM), and
  the restarted `warded-backup` container no longer shows that run in its logs — the R2
  object listing is the proof.
- **Promotion**: pushing `main` builds images but skips the `deploy` job (condition
  allows only `dev` push or `workflow_dispatch`), and no workflow deploys the CV engine;
  Runbook B now requires an explicit `workflow_dispatch`/Portainer redeploy plus manual
  `warded-model` update.
- **Issue close**: because the default branch is `dev`, the evidence PR uses
  `Refs #581`; `Close #581` belongs to the final promotion PR after post-promotion
  verification and the rollback record exist.
- **Public-safety guard vs artifact URLs**: the probe records its `--cv-url` in the JSON
  artifact, and a first soak using the raw tailnet IP failed
  `scripts/check-public-safe.sh` when the artifacts were staged. The runbook now uses
  `--add-host cv-engine:<cv-tailnet-ip>` with `--cv-url http://cv-engine:8000`; the
  container resolves the alias while the tracked artifact contains no private mesh
  address.

---

**Issue**: #581

**Date**: 2026-12-14

**Note**: `docs/lessons/INDEX.md` is not edited on feature branches (Rule 11). The index row will be appended at sprint close.