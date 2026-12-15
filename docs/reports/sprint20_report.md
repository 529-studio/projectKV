# Sprint 20 Completion Report — ProjectKV

**Period**: Sprint 20 (`0fc6fa4` -> `f0734c1` on `dev`)
**Date**: 2026-12-14
**Issues delivered**: `#569`, `#573`, `#578`–`#580`, `#587`, `#591`, `#593`, `#596`,
`#601`, `#608` (P0–P5), `#617`
**Carried over**: `#581` (live staging evidence, Track 2 BLOCKED)
**Pull Requests Merged**: 28 feature/fix/docs PRs, plus ~50 daily catalog-resync, cull and
dependency chores

---

## 1. Executive Summary

Sprint 20 finished the commuter-facing mobile work that Sprint 19's alert infrastructure
made possible, then cut the perception surface back to one runtime and one contract.

1. **Mobile P0/P1 (`#575`, `#582`–`#584`, `#590`, `#624`)**: a real `390x844` Playwright
   lane against the static export, Web Push permission-denial recovery, multi-point
   detour with ranked dry-route suggestions, a three-segment commute builder, snapshot
   tap-to-zoom with time-lapse compare, and HUD deconfliction so the header, prompt
   banner and bottom FABs stop overlapping on iPhone SE and iPhone 16.
2. **One honest runtime (`#588`, `#592`, `#597`, `#609`–`#614`, `#618`, `#633`, `#636`,
   `#640`)**: inference moved to a CPU-only slim image on the CV host; ORT threads are
   bounded and `503` rejections carry a reason; luma-diff pre-filtering, blackout gates,
   ROI masking and off-peak cadence cut wasted inference; the backend is severity-only,
   the web app dropped forecast/depth/vehicle-profile surfaces, and the forecast refit
   toolchain was removed together with its CI step. ADR-014 P0–P5 landed the perception
   honesty guard, the four-class Vietnamese detector with a per-camera serving policy,
   and gate-provenance tests.
3. **Operational truth over dashboards (`#607`, `#643`–`#645`)**: backup retention was
   cut to 7 days on a 5400 RPM disk, the staging cluster was confirmed to carry no
   Prometheus/Grafana/Loki, and the release-readiness probe was tightened to fail closed.
   The eight-panel screenshot gate in `#581` is gone because three of its eight panels
   reference metrics that are never populated.

The honest headline: the sprint closed its product scope, and `#581` still has **no live
staging evidence**. That is recorded as BLOCKED, not as passed.

---

## 2. Delivered Pull Requests

| Theme | PRs | Scope |
| :---- | :-- | :---- |
| Mobile P0 | `#575`, `#582` | Playwright `390x844` static-export lane, push denial recovery, ranked detours |
| Mobile P1 | `#583`, `#584`, `#590`, `#624` | Commute builder, snapshot zoom/time-lapse, HUD deconfliction, mono chrome + route overlay |
| CV runtime | `#588`, `#592`, `#597` | CPU-only slim image, ORT thread governance, `X-CV-Reject-Reason`, dedup, luma pre-filter |
| ADR-014 P0–P5 | `#609`, `#612`–`#614`, `#618`, `#633`, `#636`, `#640` | Honest gate, `/predict` v2, severity-only backend, slim web, P4 detector, provenance gate |
| Deploy safety | `#603`, `#629`, `#630` | `warded-model` behind a fallback profile, local fallback removed, CI jq fix |
| Harvester | `#602` | Per-camera feed breakers with bounded timeouts and stale fallbacks |
| Backup | `#607` | SQLite retention reduced to 7 days |
| Release evidence | `#643`, `#644`, `#645`, `#647` | Probe `1.1.0` + CI wiring, metrics contract + runbooks + lesson 581, README truth, executable Track 2 runbooks |

Merge commits for the release-evidence PRs: `#643` = `14a0557`, `#644` = `5ad29c1`,
`#645` = `b2a2aed`, `#647` = `f0734c1`.

---

## 3. Empirical Verification Highlights

All numbers below were produced by running the command in this workspace; no artifact was
hand-written.

```console
$ make test-tools
Ran 39 tests in 10.1s
OK

$ python3 tools/docs/docs_lint.py
19 violation(s), 19 in the baseline, 0 new, 0 stale
Pass: nothing new, nothing stale.

$ python3 tools/ci/check_evidence_integrity.py --verify-all
Evidence Integrity CI Gate: evaluated 145 artifacts.
PASS: All evidence artifacts satisfy integrity, temporal, model, and anti-spoofing gates.

$ python3 tools/ci/check_evidence_integrity.py --file docs/reports/s20_p1_local_verification.json --strict
PASS: All evidence artifacts satisfy integrity, temporal, model, and anti-spoofing gates.

$ wc -c AGENTS.md CLAUDE.md GEMINI.md docs/ONBOARDING.md docs/lessons/INDEX.md | tail -1
  30844 total
```

- **CI on `dev` at `f0734c1`**: Docs Lint, Evidence Integrity Gate, Docker Build &
  Deploy, CodeQL (actions/go/js-ts/python) all `success`.
- **`#643` checks**: 12/12 pass, `MERGEABLE`/`CLEAN`. The `Run Tools Unit Tests` step
  now executes the probe suite in the `Verify Tools & Dataset Integrity` job, so the 39
  tests are enforced rather than manual.
- **Regression coverage for the three false positives**: `1/30` success now reports
  `not_ready`; a slow failing response no longer enters p95; a Prometheus query
  returning zero series fails; a `200` scrape with an empty body fails; an incomplete
  dashboard still passes because parity is informational.
- **Track 1 artifact honesty**: `docs/reports/s20_p1_local_verification.json` records 30
  requests, all `503 no_model`, `ok_responses: 0`, window 0.015 s, verdict `not_ready`.
  That is the correct result for a host with no model weights, and it is labelled as
  such — probe `1.0.0`, `local_process`.
- **Probe tightening after that artifact**: `1.1.0` adds `--min-success-ratio` (default
  0.95), p95 over successful responses only, a non-empty backend scrape requirement and
  a non-loopback staging guard.

---

## 4. Lessons Indexed and Context Budget

Nineteen S20 lessons were appended as rows 138–156: mobile push/Playwright, Lore ontology
drift, detour ranking, commute builder, snapshot zoom, release-evidence contract,
GPU-image portability, ORT/503 semantics, luma pre-filter, fallback profiles, feed
breakers, the six ADR-014 P0–P5 lessons, orphaned-toolchain removal, and catalog field
ownership.

The always-loaded set was at 36,827 B against its 36,864 B ceiling with 375 B of index
headroom, so the rows could not fit. Rows 1–61 (the first 60) moved to a new on-demand
`docs/lessons/INDEX-archive.md` (9,245 B) and `INDEX.md` now points at it. Result:

| File | Before | After |
| :--- | -----: | ----: |
| `docs/lessons/INDEX.md` | 20,105 B | 14,122 B |
| `docs/lessons/INDEX-archive.md` | — | 9,245 B |
| Always-loaded set | 36,827 B | 30,844 B |
| Headroom to 36,864 B | 37 B | 6,020 B |

The archived guardrails are still binding, just on-demand. This buys roughly five sprints
of index growth without touching the ceilings, which is the outcome AGENTS.md Rule 11 asks
for.

---

## 5. Carried Over and Blocked

- **`#581` Track 2 — live staging soak, backup restore, failover drill, canary.** BLOCKED
  on tailnet/staging access and on operator `giangdq`. The procedure is two runbooks
  (`docs/runbooks/s20_p1_staging_soak.md`, `docs/runbooks/s20_p1_canary_promotion.md`);
  #647 then made them executable by checking them against the compose manifests and the
  handlers (probe on the stack network, `CV_BIND_ADDR` preflight, an actual archive
  download step, a passable strict-gate rule, reject-reason triage). The issue body and
  its handoff comments were rewritten on 2026-12-14 to the descoped contract. The issue
  stays open and closes with the final evidence PR (`Close #581`).
- **Dead metric gauges.** `warded_litestream_lag_seconds`, `warded_ingest_queue_depth` and
  `warded_cv_inference_latency_ms` are still registered and never set
  (`services/go-server/cmd/server/main.go:324-334`). They are documented as dead, but the
  removal is code work that did not belong in a docs sprint close.
- **Local artifact version.** `docs/reports/s20_p1_local_verification.json` was produced by
  probe `1.0.0`; regenerating it under `1.1.0` is a Sprint 21 task.

---

## 6. Non-Goals and Honest Limits

- No staging, tailnet or production soak was performed in this sprint. No dashboard
  screenshot is part of the release evidence, by decision.
- No model accuracy claim is made. ADR-014 §4 stays `BLOCKED` until validation labels are
  human-reviewed; teacher pre-labels can exercise the pipeline but never sign the gate.
- `check_evidence_integrity.py --verify-all --strict` still reports 16 grandfathered Sprint
  10 violations across 7 artifacts. They are baseline-accepted, not fixed here.
- The daily catalog sync and dependency-bump PRs are counted in the merge total but not
  itemised; they carry no product decision.
