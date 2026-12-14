# S20-P1 (#581) — Release Evidence Soak: Track 1 Local Verification & Track 2 Handoff

| Field | Value |
| :---- | :---- |
| Issue | [#581](https://github.com/529-studio/projectKV/issues/581) (S20-P1) |
| Branch | `ops/581-release-evidence-soak` |
| Head at verification | `f28611b` — Merge pull request #641 from `chore/camera-catalog-resync-20261213-63` |
| Governing ADR | [ADR-014](../ADR-014-perception-honesty-reset.md) (Perception Honesty Reset) |
| Evidence tier | **Track 1 — branch / local live** (this report). Track 2 is an operator handoff. |
| Readiness verdict | `not_ready` — honest: this host has no ONNX Runtime, no tailnet, no staging access |
| Machine-readable artifact | [`s20_p1_local_verification.json`](s20_p1_local_verification.json) — written by probe 1.0.0, see §2.4 |
| Track 2 status | **BLOCKED** — owner `giangdq`; runbooks `docs/runbooks/s20_p1_staging_soak.md` and `docs/runbooks/s20_p1_canary_promotion.md` (docs PR #644) |

Sections: [1. Scope](#1-scope-and-adr-014-re-scope) ·
[2. Track 1 results](#2-track-1-verified-results-branch--local-live) ·
[3. Observability descope](#3-observability-descope-and-operator-runbooks) ·
[4. Gate commands](#4-gate-commands-run-on-this-branch) ·
[5. Non-goals](#5-non-goals-and-what-this-report-does-not-claim)

---

## 1. Scope and ADR-014 re-scope

Issue #581 was written against the perception stack that existed before ADR-014.
Its second acceptance criterion required an "authentic INT8 edge soak + 60-camera
stress telemetry" produced by `tools/cv/deploy_edge_int8.py` and
`tools/eval/benchmark_int8_stress.py`.

That runtime no longer exists: ADR-014 §2.1 reduced the contract to **one
runtime (ONNX Runtime CPU)**, **one model (YOLOv8n detect at 640 px)** and **one
output (severity + counts + quality flags, `UNKNOWN` instead of a false
`CLEAR`)**, and commit `20a97c4` (PR #636) deleted
`tools/cv/deploy_edge_int8.py`, `tools/cv/quantize_int8.py`,
`tools/eval/benchmark_int8_stress.py` and `docker-compose.cv-edge.yml`. An
acceptance criterion naming a deleted script is unexecutable, not "pending";
a hand-made payload that only looks like an INT8 soak is prohibited by
[Rule 10](../../AGENTS.md) and rejected by
[`check_evidence_integrity.py`](../../tools/ci/check_evidence_integrity.py).

Issue #581 was split into two tracks (per ADR-014):

| Track | Producer | Character |
| :---- | :------- | :-------- |
| Track 1 — branch / local live | This branch, this workstation | Reproducible anywhere; proves mechanism, not deployment |
| Track 2 — staging / tailnet soak | `giangdq` with Tailscale and host access | Real scrape samples, real model weights, real soak window, promotion |

**Re-scoped contract measured here:** `warded-cv-engine` — ONNX Runtime CPU,
`POST /predict` **v2** (`schema_version: 2`, `status`, `traffic_severity`,
`vehicle_counts`, `quality`, `X-CV-Reject-Reason`), `GET /healthz`,
`GET /metrics`; `warded-backend` — `GET /metrics` on **3000** with a non-empty
scrape; `warded-backup` — daily SQLite archive path and failover drill.
Background: `docs/lessons/581-s20-release-evidence-soak.md` (docs PR #644).

---

## 2. Track 1 verified results (branch / local live)

### 2.1 Suites and drill

| Check | Command | Observation |
| :---- | :------ | :---------- |
| DR drill | `bash tools/dr/failover_drill.sh --report-json /tmp/dr_581.json` | exit 0; `status=pass`, `sqlite_integrity=ok`, `zero_data_loss=true`, `redis_status=skipped` |
| DR row parity | same report | primary `{verdicts: 51, push_subscriptions: 10}` == secondary `{verdicts: 51, push_subscriptions: 10}` |
| DR unit test | `python3 -m unittest tools/dr/test_failover_drill.py` | `Ran 1 test`, `OK`, 0.062 s |
| Go race suite | `cd services/go-server && go test -race ./...` | 27 packages `ok`, 4 without test files, 0 `FAIL`, exit 0 |
| Web unit suite | `cd apps/web && npm test` | 443 tests / 90 suites, `pass 443`, `fail 0`, 802.77 ms |
| Readiness + dashboard units | `python3 -m unittest tools.ops.test_grafana_dashboards tools.ops.test_verify_release_readiness` | `Ran 29 tests`, `OK`, 7.10 s (re-run 2026-12-13T15:50:43Z) |
| Docs lint | `python3 tools/docs/docs_lint.py` | 19 violations, 19 already in baseline, 0 new, 0 stale |
| Evidence integrity | `python3 tools/ci/check_evidence_integrity.py --verify-all` | 145 artifacts, PASS |

The drill report carries no clock field; it is recorded under `dr_drill` with
`timestamp_in_report: false` and is scoped as a branch/local check, not a soak
window.

### 2.2 `/metrics` access control on a tailnet address family

`services/go-server/internal/metrics/handler.go` gates `/metrics` when
`APP_ENV=production`. A throwaway in-package probe (deleted after the run) sent
requests with `RemoteAddr=<tailnet-peer-ip>`:

| Client | `METRICS_ALLOWED_CIDRS` | Result |
| :----- | :---------------------- | :----- |
| Tailscale CGNAT peer `<tailnet-peer-ip>` | defaults only | **403** |
| Tailscale CGNAT peer `<tailnet-peer-ip>` | defaults + `<tailnet-cgnat-cidr>` | **200** |
| Loopback | defaults only | **200** |

Defaults are `127.0.0.0/8, ::1/128, 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16`
— Tailscale peers are CGNAT (`<tailnet-cgnat-cidr>`, RFC 6598) and are **not**
covered; Runbook A sets the CIDR explicitly or uses the bearer token.

### 2.3 Documentation truth

The corrections ship separately from this report so the docs and the tooling can
be reviewed on their own. They fix the backend scrape target to
`warded-backend:3000` (not `:8080`), document the `warded-cv-engine:8000` job,
`METRICS_ALLOWED_CIDRS` (plural) and `METRICS_AUTH_TOKEN`, and state the CGNAT
CIDR requirement and the bearer-token option. They also record that the
dashboard has three dead panels and is not a release gate
([docs/ops/grafana/README.md](../ops/grafana/README.md)).

### 2.4 Local live probe — backend and CV engine

Run through [`tools/ops/verify_release_readiness.py`](../../tools/ops/verify_release_readiness.py)
with `--environment local_process`; window `2026-12-13T15:46:04.337306Z` ->
`2026-12-13T15:46:04.417574Z` (0.08 s), `generated_at 2026-12-13T15:46:04.417585Z`,
host `DatVTs-MacBook-Pro.local` (macOS 15.8.1 arm64, python 3.14.6).

**Artifact provenance:** `s20_p1_local_verification.json` was produced by probe
**1.0.0**, before the probe's logic was tightened (success-ratio gate, p95 over
successful responses only, stricter staging checks). It documents the local
run faithfully; it is not a 1.1.0 artifact and must not be cited as the format
or gate set that staging runs produce (Runbook A defines those).

| Target | Observation |
| :----- | :---------- |
| `GET http://127.0.0.1:3000/metrics` | HTTP 200, `text/plain; version=0.0.4`, 3225 B, 27 samples |
| Dashboard parity (8 families, informational) | complete under probe 1.0.0; it is no longer a readiness condition |
| `GET http://127.0.0.1:8000/healthz` | HTTP 200, `service=cv-engine`, `backend=ort`, **`model_loaded=false`**, `camera_policy_status=unconfigured` |
| `GET http://127.0.0.1:8000/metrics` | HTTP 200, 1275 B, 9 samples; 9/9 expected CV metrics present |
| `POST /predict` load probe | 30 requests, concurrency 10, **0 ok**, 30 x HTTP 503, `status=standby`, `X-CV-Reject-Reason=no_model`, `schema_version: 2` |
| Latency over the 30 responses (standby 503s included) | p50 4.56 ms, p90 5.74, p95 5.87, p99 6.13, max 6.23, min 2.07 |
| Frames | 8 real JPEG frames from `docs/proofs/s12_t3`, 512x288, SHA-256 pinned in the JSON artifact |

**Why `not_ready` and why that is correct:** this workstation's `python3` has no
`onnxruntime` wheel, so the engine has no graph loaded and answers standby with
`503 no_model` instead of inventing a detection. The failing checks are exactly
`cv_model_loaded` and `predict_ok_responses`; the latency SLO is recorded as
`null` because it is only meaningful when a real inference succeeds. ADR-014
§2.4 requires an unmeasured frame to be `UNKNOWN`, never `CLEAR`, so a standby
engine answering honestly is the designed behavior. This is **not** a staging
result: `--environment staging` adds a `staging_targets_not_loopback` check that
forces `not_ready` (exit 1) when either target resolves to loopback.

Real model inference and a multi-hour soak can only be produced on the staging
and CV hosts (Track 2, Runbook A).

---

## 3. Observability descope and operator runbooks

The Prometheus/Grafana/Loki observability stack — including the earlier "8 panel
screenshot" gate — was descoped from #581: the staging host class cannot carry
the extra containers, and three of the dashboard's eight panels reference
metrics that are never populated. The
Track 2 evidence set is therefore text scrapes of `/metrics`, machine-readable
probe artifacts from `tools/ops/verify_release_readiness.py`, `docker stats`
samples across the soak window, the 03:15 backup/restore check and the failover
drill. The procedures live in the runbooks, not here:

- Runbook A — `docs/runbooks/s20_p1_staging_soak.md` (staging soak and live evidence, operator)
- Runbook B — `docs/runbooks/s20_p1_canary_promotion.md` (evidence PR and canary promotion, maintainer)

Both runbooks ship in the docs PR #644; they are referenced by path rather than linked so
this tooling PR does not carry dangling links before that PR lands.

## 4. Gate commands run on this branch

```bash
python3 tools/ci/check_evidence_integrity.py --verify-all
# Evidence Integrity CI Gate: evaluated 145 artifacts.
# PASS: All evidence artifacts satisfy integrity, temporal, model, and anti-spoofing gates.

python3 tools/ci/check_evidence_integrity.py \
  --file docs/reports/s20_p1_local_verification.json --strict
# Evidence Integrity CI Gate: evaluated 1 artifacts.
# PASS: All evidence artifacts satisfy integrity, temporal, model, and anti-spoofing gates.

python3 tools/ci/check_evidence_integrity.py \
  --file docs/reports/s20_p1_release_evidence_soak.md --strict
# PASS

python3 tools/docs/docs_lint.py
# 19 violation(s), 19 in the baseline, 0 new, 0 stale
# Pass: nothing new, nothing stale.
```

The 145 artifacts include this branch's own `s20_p1_local_verification.json`
(the tree held 144 before it was staged). The JSON keeps
`generated_at >= window.end` (`2026-12-13T15:46:04.417585Z` >=
`2026-12-13T15:46:04.417574Z`), declares `environment: local_process`, and
records `readiness.status: not_ready`.

`--verify-all --strict` is not green on this branch: it reports 16
baseline-grandfathered violations in Sprint 10 artifacts (`bench_devbox_report.json`,
`bench_solution1_report.json`, `stress_test_results.json`,
`cotenancy_benchmark_v1.json`, `forecast_ablation_v2.json`,
`s10_t8_manual_evidence.json`, `docs/proofs/sprint10/forecast_insufficient_history.png`).
CI's `make evidence-lint` runs the non-strict gate, which passes because those
entries live in `.evidence-integrity-baseline.txt`; clearing them is Sprint 10
cleanup, not an obligation created here.

## 5. Non-goals and what this report does not claim

- It does **not** claim a staging, tailnet or production soak. No staging
  scrape, no canary promotion and no R2 archive verification was performed
  here; Track 2 remains BLOCKED until Runbook A produces its artifacts.
- It does **not** claim model accuracy or a passing P4 gate; ADR-014 §4 stays
  BLOCKED until human-reviewed labels exist.
- It does **not** reintroduce INT8, OpenVINO, CUDA, the edge compose path or
  the retired quantisation scripts, and no artifact here was hand-written to
  stand in for a measurement.
- `not_ready` is correct for this tier. It becomes `ready` only when Track 2
  runs against real weights and passes the success-ratio and p95 gates — the
  operator's decision point.
