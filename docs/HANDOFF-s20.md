# S20 Handoff & Sprint 21 Horizon

**Document**: `docs/HANDOFF-s20.md`
**Date**: 2026-12-14
**Repository**: `529-studio/projectKV`
**Charter**: Transition ledger for a fresh conversation: branch state, merged
deliverables, open work, settled decisions, pitfalls, and the next sprint's tasks.

**Read this first**: S20 is functionally delivered but **not fully closed**. One PR
(#643) is still awaiting review, #645 is newly opened, and
`docs/reports/sprint20_report.md` does not exist yet. Section 7 lists what must
finish before Sprint 21 starts.

---

## 1. Branch & Commit Status

- **Canonical branch**: `dev` at `5ad29c1` (`Merge pull request #644 from 529-studio/docs/581-metrics-truth`)
- **Worktree**: `dev` is clean. `.lore.bak/` is local Lore tool state, untracked and
  not part of the sprint.
- **Open PRs targeting `dev`**: #643 (probe 1.1.0 + CI wiring), #645 (README metrics
  and backup correction).
- **Merged in this sprint**: #575, #582–#584, #588, #590, #592, #597, #602, #603,
  #607, #609–#614, #618, #644, plus the daily camera-catalog resync/cull chores.

## 2. Merged Deliverables

| PR | Task | Subsystem | Delivered capability |
| :- | :--- | :-------- | :------------------- |
| #575 | S20-P0 | `apps/web` | `390x844` Playwright mobile verification and Web Push denial recovery |
| #582 | S20-P0 | `internal/corridor`, `apps/web` | Multi-point detour with ranked dry-route suggestions |
| #583, #584 | S20-P1 | `apps/web` | Multi-segment commute builder; snapshot tap-to-zoom and time-lapse compare |
| #588 | S20 | `docker-compose.cv.yml` | Inference moved to a CPU-only slim image on the CV host, ONNX Runtime only |
| #592, #597 | S20 | `services/cv-engine/server.py` | ORT thread governance, `503` load shedding, pre-inference frame dedup, luma-diff/blackout/ROI pre-filter, adaptive off-peak cadence |
| #602 | S20 | `internal/harvester` | Per-camera breakers with bounded timeouts and stale fallbacks |
| #609–#614, #618 | ADR-014 P0–P3 | `services/*`, `apps/web` | Perception honesty reset: ORT CPU + `/predict` v2, severity-only backend, slimmed web, orphaned forecast toolchain removed |
| #607 | S20 | `docker-compose.stg.yml` | SQLite backup retention reduced to 7 days |
| #644 | #581 Track 1 | `docs/` | Metrics contract corrected, two Track 2 runbooks, lesson 581 |

## 3. Open Issues & Backlog

- **#581** — S20-P1 release evidence soak. Track 1 (probe, docs, runbooks) is
  delivered; **Track 2 (live staging soak, backup restore, failover drill, canary)**
  remains **BLOCKED** on operator `giangdq` and staging/tailnet access. Issue body and
  the handoff comment on it were rewritten on 2026-12-14 to the descoped contract.
- **#643** — probe `1.1.0`, regressions, `make test-tools`, CI wiring, Track 1 report.
  Open, 12/12 checks green, `MERGEABLE`/`CLEAN`, no review yet. It cannot be merged by
  an agent (Rule 5).
- **#645** — README `/metrics` and backup claims corrected. Open, awaiting review.
- No other open issue exists in the repo as of this handoff.

## 4. Settled Architectural Decisions

- **One runtime, one contract** — ONNX Runtime CPU, `/predict` v2
  (`schema_version: 2`), severity-only output. INT8, OpenVINO, CUDA, the edge compose
  path, segmentation/depth/hazard/PCU/forecast are retired — `docs/ADR-014-perception-honesty-reset.md`.
- **No monitoring stack on the host being measured** — no Prometheus, Grafana or Loki
  on staging; the dashboard is an optional off-host template and never a release gate —
  `docs/ops/grafana/README.md`.
- **Metrics contract** — backend `GET /metrics` on **3000**; `METRICS_ALLOWED_CIDRS`
  (plural; the singular form is never read); Tailscale CGNAT is **not** in
  `DefaultAllowedCIDRs`, so a tailnet scraper needs the CIDR added explicitly or
  `METRICS_AUTH_TOKEN`; CV `/metrics` on **8000** with no auth and no published host
  port on the backend — `services/go-server/internal/metrics/handler.go`.
- **Backup** — daily 03:15 `Asia/Ho_Chi_Minh`, WAL-safe `sqlite3 VACUUM INTO`, gzip,
  `rclone` to `r2:homelab-backup/warded/`, 7-day retention. `sqlite3 .backup` is
  prohibited by `tools/ci/check_deploy_manifests.py` — `docker-compose.stg.yml`.
- **Release evidence is endpoint-based** — non-loopback `/metrics` scrape, probe JSON,
  `docker stats`, backup restore, failover drill. No screenshot gate —
  `docs/runbooks/s20_p1_staging_soak.md`.
- **Readiness fails closed** — probe `1.1.0`: non-empty backend scrape, success ratio
  >= 0.95 (`--min-success-ratio`), p95 over successful responses only, non-loopback
  staging guard, and at least one Prometheus series per query when that flag is used —
  `tools/ops/verify_release_readiness.py`.

## 5. Pitfalls Encountered

- **`docs_lint` cannot see untracked files.** Links to files that exist only in a
  sibling PR pass locally and fail in CI after commit. Cost: one failed CI round on
  #643. Do not trust a local docs-lint pass for a file you have not committed.
- **Presence is not liveness.** `ok_responses > 0` reported `ready` with 1 success out
  of 30; three dashboard panels reference metrics that are registered but never `Set`
  (`warded_litestream_lag_seconds`, `warded_ingest_queue_depth`,
  `warded_cv_inference_latency_ms`) and always render 0. Do not build a gate on a
  metric you have not seen change.
- **The 8-panel screenshot gate was unachievable.** It survived in #581 as an
  acceptance criterion after the stack was descoped. Building to satisfy it would have
  meant fabricating panel data (Rule 10). It is removed; do not reintroduce it.
- **The backend publishes no host port.** A `curl http://<staging-host>:3000/metrics`
  from a laptop cannot work; the probe runs on the staging host or in a container
  joined to `core-network`.
- **`sqlite3 .backup` thrashes.** On 2026-11-24 a 558 MB `.backup` ran four hours on
  the 5400 RPM disk without converging. Use `VACUUM INTO`.
- **`--verify-all --strict` is not green by design.** 16 grandfathered Sprint 10
  violations across 7 artifacts remain. The per-file `--strict` run is the gate; do not
  edit Sprint 10 artifacts from an unrelated branch.

## 6. Sprint 21 Horizon: next tasks

1. **Track 2 live evidence** — operator `giangdq` runs
   `docs/runbooks/s20_p1_staging_soak.md` on staging and returns probe artifacts,
   `docker stats`, backup restore and drill JSON; the evidence PR closes #581 via
   `Close #581`.
2. **Canary promotion** — maintainer runs `docs/runbooks/s20_p1_canary_promotion.md`,
   records the previous known-good image tag and the rollback trigger.
3. **Remove the three dead gauges** — `services/go-server/cmd/server/main.go:324-334`,
   with a regression test proving the exposition has no always-zero family.
4. **Re-align the dashboard to reality** —
   `docs/ops/grafana/projectkv-operations-dashboard.json`,
   `tools/ops/test_grafana_dashboards.py`: drop or replace the three dead panels and
   cover the six real operational families the dashboard does not show.
5. **Regenerate the local verification artifact with probe 1.1.0** —
   `docs/reports/s20_p1_local_verification.json` currently records a `1.0.0` run.
6. **ADR-014 §4 P4 gate** — human-reviewed teacher labels in `tools/eval/labels/`,
   then `make eval-detect`; the gate is `BLOCKED`, not failed.
7. **Mobile viewport regression** — re-check `390x844` and `1280x720` with Playwright
   after any new HUD work (`apps/web/src/app/page.tsx`).
8. **Docs debt sweep** — `README.vi.md` parity and `docs/lessons/INDEX.md` row
   addition for lesson 581 belong to the sprint-close commit, not a feature branch.

## 7. Open Questions For The Human

- **When does S20 close?** #643 (tooling) and #645 (README) are unmerged and
  `docs/reports/sprint20_report.md` does not exist. `tools/sprint/close.sh --sprint 20`
  warns about the missing report. Options: merge #643/#645 first and then write the
  report, or write the report now declaring Track 2 blocked.
- **Who reviews #643?** It is the only gate between S20 and S21 and no agent may merge
  it (Rule 5). The probe tightening is the reason the old acceptance criterion in #581
  was false-positive-prone, so a review of the three regressions is worth the time.
- **Does Track 2 have a date?** #581 has been BLOCKED on staging access since
  sprint start; without a window, S21 tasks 1–2 cannot be scheduled.
