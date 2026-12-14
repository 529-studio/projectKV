# S20-P1 Runbook A — Staging Soak & Live Evidence (operator)

Audience: operator `giangdq`. Issue: [#581](https://github.com/529-studio/projectKV/issues/581)
(S20-P1, Track 2). Governing decision record:
[ADR-014](../ADR-014-perception-honesty-reset.md). Companion maintainer runbook:
[s20_p1_canary_promotion.md](s20_p1_canary_promotion.md).

Active effort: 60–90 minutes plus a 60–120 minute soak window (the probe loop
and `docker stats` sampling run unattended across it). This runbook produces the
live evidence that the Track 1 report, `docs/reports/s20_p1_release_evidence_soak.md`
(shipped in the companion tooling PR), declares BLOCKED. The observability stack (Prometheus/Grafana) was descoped from
#581 because the shared host could not carry it, so there is no dashboard or
screenshot gate: text scrapes of `/metrics`, probe artifacts, resource samples,
backup/restore and the failover drill are the complete evidence set.

Sections: [1. Prerequisites](#1-prerequisites-and-safety) ·
[2. Preflight](#2-preflight) · [3. Probe runs](#3-probe-runs-smoke-then-soak-loop) ·
[4. Resource sampling](#4-resource-sampling-during-the-soak-window) ·
[5. Backup and restore](#5-backup-and-restore-verification) ·
[6. Failover drill](#6-failover-drill) ·
[7. Exit criteria](#7-exit-criteria) ·
[8. Evidence packaging](#8-evidence-packaging).

## 1. Prerequisites and safety

| Requirement | Detail |
| :---------- | :----- |
| Tailnet membership | Workstation and both deployment hosts on the same tailnet. |
| Host access | SSH to `<staging-host>` (backend/frontend/backup) and to the CV engine host, plus Docker access on both. |
| Secrets | `METRICS_BEARER_TOKEN` for the backend `/metrics` gate (set when `APP_ENV=production`). |
| Tooling on `<staging-host>` | `python3` (3.11+), `sqlite3`, `jq`, `rclone` configured for the `r2:` remote, and the branch checkout (the probe runs there). |

Safety rules:

- Never paste the bearer token into shell history, commit messages, tickets or
  any file under `docs/`. Export it per-session from the secret store and
  redact it before sharing any log.
- Do not set `CV_CAMERA_POLICY`: the P4 gate (ADR-014 §4) is still BLOCKED and
  `camera_policy_status` must stay `unconfigured`.
- Never edit an artifact by hand; `tools/ci/check_evidence_integrity.py
  --strict` rejects re-stamped or hand-written files.

## 2. Preflight

```bash
tailscale status   # expect <staging-host> and the CV engine host both Online

ssh <operator>@<staging-host> \
  'docker ps --format "table {{.Names}}\t{{.Status}}" | grep -E "warded-(backend|frontend|backup)"'
ssh <operator>@<cv-engine-host> \
  'docker ps --format "table {{.Names}}\t{{.Status}}" | grep warded-cv-engine'

curl -fsS http://<cv-engine-host>:8000/healthz \
  | jq '{service,backend,status,model_loaded,camera_policy_status}'
```

Pass conditions:

- `warded-backend`, `warded-frontend`, `warded-backup` `Up` on `<staging-host>`;
  `warded-cv-engine` `Up` on the CV host with the stock YOLOv8n ONNX graph
  present (`docker exec warded-cv-engine ls -l /app/models/yolov8n.onnx`, > 1 MB).
- `/healthz` shows `model_loaded=true`; if `false`, stop and redeploy the engine
  first — a standby engine only answers `503 no_model`, so the soak would fail
  for a reason that is not a soak result.
- `camera_policy_status=unconfigured`.

Network facts (do not work around them): the backend publishes no host port, so
the probe runs on `<staging-host>` (or in a container joined to `core-network`)
and targets `http://warded-backend:3000`; the CV engine is on another host, so
target `http://<cv-engine-host>:8000` over the tailnet.

## 3. Probe runs: smoke, then soak loop

`tools/ops/verify_release_readiness.py` is the single evidence tool. Flags:
`--environment staging` (adds a `staging_targets_not_loopback` check),
`--backend-url`, `--cv-url`, `--concurrency`, `--requests`,
`--min-success-ratio` (default 0.95), `--bearer-token` (or env
`METRICS_BEARER_TOKEN`), `--output-json`, `--timeout`. `--prometheus-url`
still exists but is optional; no gate needs it.

Smoke run (one shot):

```bash
export METRICS_BEARER_TOKEN=...  # from the secret store, never from a file
python3 tools/ops/verify_release_readiness.py --environment staging \
  --backend-url http://warded-backend:3000 \
  --cv-url http://<cv-engine-host>:8000 \
  --concurrency 10 --requests 30 \
  --output-json docs/reports/s20_p1_staging_verification_smoke.json
echo "exit=$?"
```

If the smoke run is `ready` (exit 0), start the soak loop — one artifact per
run, stamped with the time:

```bash
# From the repo checkout on <staging-host>, inside tmux/screen for the window.
SOAK_MINUTES=90; CADENCE=300; END=$(( $(date +%s) + SOAK_MINUTES*60 ))
while [ "$(date +%s)" -lt "$END" ]; do
  STAMP=$(date +%H%M)
  python3 tools/ops/verify_release_readiness.py --environment staging \
    --backend-url http://warded-backend:3000 \
    --cv-url http://<cv-engine-host>:8000 \
    --concurrency 10 --requests 30 \
    --output-json "docs/reports/s20_p1_staging_verification_${STAMP}.json"
  echo "$(date -u +%FT%TZ) probe_exit=$? stamp=${STAMP}" >> /tmp/soak_probe.log
  sleep "$CADENCE"
done
cp "$(ls -1t docs/reports/s20_p1_staging_verification_*.json | head -1)" \
  docs/reports/s20_p1_staging_verification_final.json
```

What `ready` requires, every run: backend `GET /metrics` 200 and non-empty;
CV `GET /healthz` 200 with `model_loaded=true`; CV `/metrics` complete;
`POST /predict` success ratio >= `--min-success-ratio` (0.95); p95 over
successful responses only < 250 ms; with `--environment staging`, neither
target resolves to loopback (the guard that makes a relabelled local probe
impossible).

Exit codes: `0` = `ready`, keep the artifact and continue; `1` = `not_ready` —
a gate failed, read `failed_checks` in the artifact and the console, fix the
deployment, and restart the window (a window containing known-failed runs
cannot be presented as clean); `2` = usage error (bad URL/arguments), no verdict
was produced, fix the invocation — it does not count as a soak failure. A run
that wrote no artifact (connection error mid-probe) must be logged in
`/tmp/soak_probe.log` and explained in the PR.

## 4. Resource sampling during the soak window

Purpose: prove the soak did not strangle the host. Same cadence as the probe:

```bash
SOAK_MINUTES=90; CADENCE=300; END=$(( $(date +%s) + SOAK_MINUTES*60 ))
echo "timestamp,name,cpu_pct,mem_usage,mem_pct,net_io,block_io" > /tmp/soak_docker_stats.csv
while [ "$(date +%s)" -lt "$END" ]; do
  docker stats --no-stream --format \
    '{{.Name}},{{.CPUPerc}},{{.MemUsage}},{{.MemPerc}},{{.NetIO}},{{.BlockIO}}' \
    | awk -v ts="$(date -u +%FT%TZ)" -F, 'BEGIN{OFS=","}{print ts,$1,$2,$3,$4,$5,$6}' \
    >> /tmp/soak_docker_stats.csv
  sleep "$CADENCE"
done
```

Review before exit: no container pinned near 100% CPU across consecutive
samples, no container approaching its memory limit, host still responsive.
The CSV is supplementary (not a machine-readable gate); keep it out of
`docs/reports/` and attach it to the PR description instead.

## 5. Backup and restore verification

The `warded-backup` sidecar archives the SQLite database daily at 03:15
`Asia/Ho_Chi_Minh` (`VACUUM INTO` to a gzip archive, uploaded with `rclone` to
`r2:homelab-backup/warded/`, retention 7 days).

```bash
ssh <operator>@<staging-host> 'docker logs --tail 40 warded-backup'
ssh <operator>@<staging-host> 'rclone ls r2:homelab-backup/warded/ | tail -5'
```

Expect a fresh 03:15 ICT archive and an `Up` container. Restore the newest
archive into a scratch volume (never over the live database):

```bash
sqlite3 /restore/camera-view.db 'PRAGMA integrity_check;'                      # expect: ok
sqlite3 /restore/camera-view.db 'SELECT COUNT(*) FROM camera_verdicts;'
sqlite3 /restore/camera-view.db 'SELECT MAX(observed_at) FROM hotset_verdict_history_v2;'
```

Record the integrity output, the row count and the newest `observed_at`.
Full procedure: [sqlite_backup_restore.md](sqlite_backup_restore.md). If the
restore fails (non-`ok` integrity, unreadable archive, missing table), stop:
record the exact command, output and archive name, and open a bug on #581
instead of an evidence PR.

## 6. Failover drill

```bash
bash tools/dr/failover_drill.sh --report-json docs/reports/s20_p1_staging_failover_drill.json
# Add --redis-addr <redis-host>:6379 when a reachable Redis serves the deployment.
```

Pass: exit 0 with `status=pass`, `sqlite_integrity=ok`, `zero_data_loss=true`
and primary/secondary row parity. `redis_status=skipped` is acceptable only
when no Redis exists in the deployment.

## 7. Exit criteria

| # | Artifact | Pass condition |
| :--- | :------- | :------------- |
| 1 | Smoke JSON | exit 0 before the window starts |
| 2 | Soak probe JSONs | every run exit 0; final artifact `ready`, ratio >= 0.95, p95 < 250 ms, `model_loaded=true`, non-loopback targets |
| 3 | `docker stats` samples | cover the window; no sustained saturation |
| 4 | Backup evidence | 03:15 ICT archive in `r2:homelab-backup/warded/`; restore `integrity_check=ok`; row count and `MAX(observed_at)` recorded |
| 5 | Failover drill JSON | `status=pass`, row parity, `zero_data_loss=true` |

Stop conditions — do not open the evidence PR if any occurred: a soak run
exited 1 without a documented deployment fix and a restarted window; the
restore check failed; the drill failed; the model was unloaded at any point; an
artifact was edited by hand. Record the failure on #581 and wait for the
maintainer's call.

## 8. Evidence packaging

Files for the final evidence PR (targeting `dev`; description must start with
`Close #581` per Rule 9):

- `docs/reports/s20_p1_staging_verification_final.json` plus the per-run
  artifacts (or a listing of them if the PR is too large).
- `docs/reports/s20_p1_staging_failover_drill.json`.
- Backup log excerpt, `rclone` object listing and restore command outputs.
- The `docker stats` sample file and the deployment SHA under test.

Run the gates and paste the real output into the PR:

```bash
python3 tools/ci/check_evidence_integrity.py --file docs/reports/s20_p1_staging_verification_final.json --strict
python3 tools/ci/check_evidence_integrity.py --verify-all --strict
python3 tools/docs/docs_lint.py
```

The per-file `--strict` run must PASS. If `--verify-all --strict` reports
baseline-grandfathered violations in older sprint artifacts, note them and
defer to the maintainer (Runbook B owns that call); do not edit Sprint 10
artifacts from this branch. Then hand over to
[s20_p1_canary_promotion.md](s20_p1_canary_promotion.md) — promotion is the
maintainer's decision, not the operator's.
