# 617 — Orphaned forecast refit toolchain after the P2 backend cutover

## Context

#613 (608 P2) deleted `services/go-server/internal/forecast` — package, route,
reloader job, adapters, and `ENABLE_FORECAST`. That commit removed the
*consumer* of the forecast artifacts but left every *producer* and *deployment*
surface in place:

- `tools/forecast/` (trainer, feature extractor, backtest, fixtures) still
  promoted `prototype_v1.json` into a directory that no longer exists.
- `make test-forecast` (invoked by `Verify Tools & Dataset Integrity`) ran
  `go test ./internal/forecast/...` from a Python test and failed with
  `lstat ./internal/forecast/: no such file or directory`.
- `docker-compose.stg.yml` still started `warded-forecast-cron`, and the
  backend still received `FORECAST_MODEL_PATH` and
  `FORECAST_MODEL_RELOAD_INTERVAL_SEC`.
- `deploy/k8s/forecast-refit-cronjob.yaml` plus the systemd service/timer still
  scheduled refits.
- `tools/ci/check_deploy_manifests.py` still asserted invariants on all of the
  above.

Because `Verify Tools & Dataset Integrity` runs on every merge to `dev`, the
whole branch went red from 05b0625 onward, blocking every open PR (615, 616).

## Decision

Remove the producer and operations surface together, in one change, rather than
patching the CI test to skip a consumer that no longer exists.

- Delete `tools/forecast/`, the k8s CronJob, and the systemd units.
- Drop `make test-forecast`, `make train-forecast`, and
  `make train-forecast-daemon`.
- Drop the `Verify Forecast Toolchain` CI step.
- Drop the `warded-forecast-cron` sidecar, the two backend forecast env vars,
  and `/app/data/forecast` from the init container.
- Drop the forecast-specific validators and their unit tests from
  `tools/ci/check_deploy_manifests.py`; keep the backup, init-volume, model
  fallback, and CV compose validators.
- Update `docs/runbooks/sqlite_backup_restore.md` for the smaller sidecar set.

Historical material stays as written: ADRs, sprint reports, past lessons, and
`docs/reports/forecast_*` are evidence of what shipped at the time. The old
history tables also stay (read-only), per the P2 decision.

## Consequences

- The refit pipeline can be rebuilt from the reports and lessons if the
  severity-only history proves trustworthy after the 30-day window; nothing is
  silently wiring artifacts into a dead path in the meantime.
- `dev` returns to green without re-adding a package the P2 decision retired.
- `make lint-deploy` now validates only manifests that exist.

## Verification

- `python3 tools/ci/check_deploy_manifests.py` passes against the live repo.
- `python3 -m unittest tools.ci.check_deploy_manifests_test` passes.
- `make test-forecast` no longer exists, so `Verify Tools & Dataset Integrity`
  does not invoke Go code from a deleted package.
