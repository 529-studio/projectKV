# S20-P1 Runbook A — Staging Soak & Live Evidence (operator)

Audience: operator `giangdq`. `giangdq` also holds the maintainer role for Track 2, so
there is no handover: the only step they may not perform alone is merging their own
evidence PR (Rule 5). The reviewer/merger is the other account with write access,
`@thdat-vu`. Issue: [#581](https://github.com/529-studio/projectKV/issues/581)
(S20-P1, Track 2). Governing decision record:
[ADR-014](../ADR-014-perception-honesty-reset.md). Companion runbook:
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
| Host access | SSH to `<staging-host>` (runs `warded-backend`, `warded-frontend`, `warded-backup`) and to the CV engine host `<cv-engine-host>` (SSH as the operator user), plus Docker access on both. |
| Secrets | `METRICS_BEARER_TOKEN` for the probe **only when** the backend runs `APP_ENV=production`; its value must equal the backend's `METRICS_AUTH_TOKEN` (or the backend's `DEV_ACCESS_TOKEN` fallback). With the compose default `APP_ENV=staging`, `/metrics` is served openly and no token is needed. |
| CV reachability | The probe container on `<staging-host>` must reach `warded-model` on `<cv-engine-host>` at `http://<cv-tailnet-ip>:8000`. The live engine is a standalone container on the guest (not the `docker-compose.cv.yml` stack); verify its published port is scoped to the tailnet IP (`<cv-tailnet-ip>:8000`) in section 2 before the window, not during it. |
| Probe runtime | `python3` 3.11+ **inside a container on `core-network`**, not in the host shell: `docker-compose.stg.yml` publishes no host port, so `warded-backend` resolves only inside that Docker network. The probe is stdlib-only, so `python:3.11-slim` needs no `pip install`. |
| Host tooling | `sqlite3`, `jq`, `git`, and `docker` on `<staging-host>`. Host-side `rclone` is **not** required; the restore in section 5 uses the configuration already inside `warded-backup`. |

Safety rules:

- Never paste the bearer token into shell history, commit messages, tickets or
  any file under `docs/`. Export it per-session from the secret store and
  redact it before sharing any log.
- Do not set `CV_CAMERA_POLICY`: the P4 gate (ADR-014 §4) is still BLOCKED and
  `camera_policy_status` must stay `unconfigured`.
- Never edit an artifact by hand; `tools/ci/check_evidence_integrity.py
  --strict` rejects re-stamped or hand-written files.
- Do not route `/metrics` through the public tunnel. With the compose default
  `APP_ENV=staging` the handler serves it openly, and an ingress container sits
  in an RFC 1918 range that the production allowlist would accept. Keep the
  scrape path on the tailnet; if the host's ingress rule already exposes the
  whole host name, confirm `/metrics` is blocked there before starting.

## 2. Preflight

Open **one** SSH session to `<staging-host>` and run every command in this runbook
there, except the ones that name another host. Nothing in this runbook runs in the
workstation shell after this point.

```bash
command -v sqlite3 >/dev/null || { echo "sqlite3 is required on <staging-host>"; exit 1; }
tailscale status   # expect <staging-host> and <cv-engine-host> both Online

# The stack network is `${DOCKER_NETWORK:-core-network}`; read the real name.
NET=$(docker inspect -f \
  '{{range $k, $v := .NetworkSettings.Networks}}{{$k}}{{end}}' warded-backend)
test -n "$NET" || { echo "warded-backend is not running"; exit 1; }
echo "network=$NET"

# <staging-host> runs three long-lived containers; warded-init-vol is a one-shot
# init container and is expected to be Exited (0).
docker ps --format 'table {{.Names}}\t{{.Status}}' | grep -E 'warded-(backend|frontend|backup)'
ssh <operator>@<cv-engine-host> \
  'docker ps --format "table {{.Names}}\t{{.Status}}" | grep warded-model'

# Backend reachability from inside the network the probe will use.
docker run --rm --network "$NET" python:3.11-slim python -c \
  'import urllib.request as u; print(u.urlopen("http://warded-backend:3000/health").status)'

# CV engine reachability from the same container network.
docker run --rm --network "$NET" --add-host cv-engine:<cv-tailnet-ip> \
  python:3.11-slim python -c \
  'import urllib.request as u,json; print(json.load(u.urlopen("http://cv-engine:8000/healthz")))'
```

Pass conditions:

- `warded-backend`, `warded-frontend`, `warded-backup` `Up` on `<staging-host>`
  (`warded-init-vol` is a one-shot init container and is expected to be `Exited (0)`);
  `warded-model` `Up` on `<cv-engine-host>` with the serving ONNX graph present
  (`ssh <operator>@<cv-engine-host> 'docker exec warded-model ls -l /app/models/yolov8n_640.onnx'`, > 1 MB).
- The backend check prints `200`. If it prints anything else, stop: the probe
  would fail every run for a routing reason, not a soak reason.
- The CV check prints a JSON body with `model_loaded=true`; if `false`, stop and
  redeploy the engine first — a standby engine only answers `503 no_model`, so
  the soak would fail for a reason that is not a soak result.
- The CV check also prints `camera_policy_status=unconfigured`. If that field is
  absent, the running engine image predates the serving contract — redeploy the
  engine from the commit under test before the window.
- If the CV check cannot connect, the engine is not bound to a tailnet address: follow
  "Binding the CV engine to the tailnet" below. Do not swap in `localhost`; the probe
  container is not on the engine host.

### Binding the CV engine to the tailnet (when the CV check fails)

The live engine on `<cv-engine-host>` is a standalone container named `warded-model`.
Inspect its actual port binding on the CV host:

```bash
ssh <operator>@<cv-engine-host> 'docker inspect warded-model \
  --format "{{range $p, $c := .HostConfig.PortBindings}}{{range $c}}{{.HostIp}}:{{.HostPort}}{{end}}{{end}}"'
ssh <operator>@<cv-engine-host> 'docker port warded-model'
```

If the bind address is `0.0.0.0` or `127.0.0.1`, recreate the container bound to the
guest tailnet IP (`<cv-tailnet-ip>:8000:8000`) using the canonical run flags recorded in
the private infrastructure `cv-engine-host` runbook, then re-run the reachability check.
Do not use `docker-compose.cv.yml` for this host: that file expects an external
`core-network` and `/home/ubuntu/cv-engine` paths that do not exist on the guest. Bind to
the tailnet IP specifically — `0.0.0.0` also exposes the engine on every guest interface.

### Prove `/metrics` is not exposed through the tunnel

With `APP_ENV=staging` the handler has no auth at all, and an ingress container in an
RFC 1918 range would satisfy the production allowlist too. The tunnel route sends only
`^/(api|ws|health|swagger)(/|$)` to `warded-backend:3000`; every other path falls through
to the frontend catch-all. From a machine **off** the tailnet:

```bash
curl -sS -D /tmp/warded_metrics_headers -o /tmp/warded_metrics_body \
  https://warded.529studio.site/metrics
head -1 /tmp/warded_metrics_headers
grep -i '^content-type:' /tmp/warded_metrics_headers
grep -c '^warded_' /tmp/warded_metrics_body || true
```

Pass: the response is `403`/`404`, **or** it is the frontend SPA catch-all
(`Content-Type: text/html`, HTML body, `grep -c '^warded_'` prints `0`). The backend
`/metrics` must never appear off-tailnet: a `200` whose body contains `warded_` Prometheus
lines is a leak and blocks the window until `/metrics` is blocked at ingress. Record the
status, content type, and `warded_` line count in the PR.

### Record the build under test

The evidence must name the artifact it tested. On `<staging-host>`:

```bash
docker inspect warded-backend warded-frontend \
  --format '{{.Name}} {{.Config.Image}}'
docker image inspect "$(docker inspect warded-backend --format '{{.Config.Image}}')" \
  --format '{{index .RepoDigests 0}}'
docker image inspect "$(docker inspect warded-frontend --format '{{.Config.Image}}')" \
  --format '{{index .RepoDigests 0}}'
ssh <operator>@<cv-engine-host> \
  'docker inspect warded-model --format "{{.Name}} {{.Config.Image}}"; \
   docker image inspect "$(docker inspect warded-model --format "{{.Config.Image}}")" \
     --format "{{index .RepoDigests 0}}"'
```

The workflow tags every build with its commit (`…-backend:<sha>`) and also moves the
`dev`, `stg-latest` and `latest` tags. A running `:dev`/`:stg-latest`/`:latest` container
therefore does not name its commit — record the digest, and compare it with the digest of
`…-backend:<commit-under-test>`. If they differ, redeploy that tag and restart preflight;
otherwise the window measures a different build than the PR claims.

Network facts (do not work around them):

- `docker-compose.stg.yml` publishes **no** host port for any service. A shell on
  `<staging-host>` cannot resolve `warded-backend`, and no `http://<staging-host>:3000`
  exists. The probe runs in a container joined to `"$NET"` and targets
  `http://warded-backend:3000`.
- The CV engine is on another host, so target its tailnet **IP** (`<cv-tailnet-ip>`)
  from that container. MagicDNS names (`*.ts.net`) do not reliably resolve inside
  Docker unless the daemon is configured to forward them.
- The CV engine is not deployed by the GitHub Actions workflow. Record its tag and
  digest from `<cv-engine-host>` and ensure it corresponds to the commit under test;
  redeploy it manually if it does not.
- `--environment staging` rejects literal `127.0.0.1` / `localhost` targets. It is
  a string check, so it does **not** prove tailnet transport by itself: record the
  provenance in section 8 to make that claim.

## 3. Probe runs: smoke, then soak loop

`tools/ops/verify_release_readiness.py` is the single evidence tool. Flags:
`--environment staging` (adds a `staging_targets_not_loopback` check),
`--backend-url`, `--cv-url`, `--concurrency`, `--requests`,
`--min-success-ratio` (default 0.95), `--bearer-token` (or env
`METRICS_BEARER_TOKEN`), `--output-json`, `--timeout`. `--prometheus-url`
still exists but is optional; no gate needs it.

Artifacts under `docs/reports/` are tracked in a public repo, and
`scripts/check-public-safe.sh` rejects private mesh addresses inside them. Give the probe
container a Docker network alias and pass the alias URL: `--add-host
cv-engine:<cv-tailnet-ip>` plus `--cv-url http://cv-engine:8000`. The container resolves
the alias to the real tailnet IP; the artifact records only the public-safe alias.

Define the probe once per shell session, **from the commit under test**, in the repo
checkout on `<staging-host>`:

```bash
cd "<repo-checkout-on-staging-host>"
git fetch origin --quiet && git checkout "<commit-under-test>"
git rev-parse HEAD          # record this: probe code and artifacts both come from this tree
```

Pull `python:3.11-slim` before the window starts:

```bash
docker pull python:3.11-slim

export METRICS_BEARER_TOKEN=...   # only when APP_ENV=production; never from a file

probe() {
  docker run --rm --network "$NET" \
    --add-host "cv-engine:<cv-tailnet-ip>" \
    -v "$PWD":/work -w /work --user "$(id -u):$(id -g)" \
    -e METRICS_BEARER_TOKEN \
    python:3.11-slim python3 tools/ops/verify_release_readiness.py "$@"
}
```

Smoke run (one shot):

```bash
probe --environment staging \
  --backend-url http://warded-backend:3000 \
  --cv-url http://cv-engine:8000 \
  --concurrency 10 --requests 30 \
  --output-json docs/reports/s20_p1_staging_verification_smoke.json
rc=$?; echo "exit=$rc"
```

If the concurrency-10 smoke fails only `predict_p95_latency_under_250ms` and
`reject_reasons` is empty, the 4-vCPU guest is latency-saturated at 10-way load
rather than shedding. Measure 30-request runs at concurrency 2 and 4 (repeat
twice each), choose the highest level that passes repeatedly with margin, and
record the chosen concurrency plus all measurement outputs in the PR. On
2026-12-15 concurrency 2 gave p95 89-141 ms while concurrency 10 varied from
~170 ms to ~600 ms. Do not claim 10-way concurrency in the PR if the window
ran at a lower level. Then start the soak loop at that chosen level:

```bash
# From the repo checkout on <staging-host>, inside tmux/screen for the window.
CONCURRENCY=2   # replace with the highest level that passed the repeated smoke
SOAK_MINUTES=90; CADENCE=300; END=$(( $(date +%s) + SOAK_MINUTES*60 ))
while [ "$(date +%s)" -lt "$END" ]; do
  STAMP=$(date -u +%Y%m%dT%H%M%SZ)
  probe --environment staging \
    --backend-url http://warded-backend:3000 \
    --cv-url http://cv-engine:8000 \
    --concurrency "$CONCURRENCY" --requests 30 \
    --output-json "docs/reports/s20_p1_staging_verification_${STAMP}.json"
  rc=$?                     # capture before any other command replaces $?
  echo "$(date -u +%FT%TZ) probe_exit=${rc} stamp=${STAMP}" >> /tmp/soak_probe.log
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

### Troubleshooting the smoke run

`--frames-dir` defaults to `docs/proofs/s12_t3` (8 genuine JPEG camera frames tracked
in this repo), and the probe container mounts the checkout at `/work`, so no frame
upload is needed. `X-Camera-ID` is the file stem, and any id is served while
`camera_policy_status=unconfigured` (`evaluate_camera_policy` returns
`policy_unconfigured`), so no allowlist is required for the soak.

A normal, healthy frame answers HTTP 200 with `status: ok`. `status: degraded` or
`shed` counts against the 0.95 ratio even though the HTTP code is 200, so read
`reject_reason_counts` in the artifact **before** touching the deployment:

| Dominant reason | What it means | Action |
| :-------------- | :------------ | :----- |
| `no_model` | engine in standby, graph not mounted | redeploy the engine with `yolov8n_640.onnx` mounted, then restart the window; do not soak a standby engine |
| `queue_timeout` or p95-only failure | the bounded queue shed the load or the guest is latency-saturated | find the real capacity: run repeated smoke at `--concurrency 2` and `--concurrency 4` with `--requests 30`, then hold the whole window at the highest level that stays `ready` and record it in the PR. Do not claim 10-way concurrency on a host that cannot serve it |
| `low_quality_blur` / `night` | the pre-filter rejected a stored frame | the frame set is the suspect, not the host. Replace it with other genuine JPEGs from the same cameras via `--frames-dir` and record the change; never lower `--min-success-ratio` to make the run pass |
| `camera_policy_error` | a policy file is mounted but unreadable | unset `CV_CAMERA_POLICY`; Track 2 requires `unconfigured` |
| connection error, no artifact written | routing, not inference | go back to section 2; this is not a soak result |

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
The CSV is supplementary (not a machine-readable gate). A PR description cannot
attach files, so commit it as `docs/reports/s20_p1_staging_docker_stats.csv` — the
integrity gate only judges `.json` there — or paste it inline in a fenced block. Do not
put it under `docs/proofs/`, which the gate does scan for images and JSON.

## 5. Backup and restore verification

The `warded-backup` sidecar archives the SQLite database daily at 03:15
`Asia/Ho_Chi_Minh` (`VACUUM INTO` to a gzip archive, uploaded with `rclone` to
`r2:${BACKUP_BUCKET_NAME:-homelab-backup}/warded/`, retention 7 days).

```bash
# 1. Confirm the night ran. The sidecar may have restarted since the schedule, so
#    docker logs are supplementary; the R2 listing below is the proof.
docker logs --tail 40 warded-backup || true

# 2. List the newest archive from inside the container (it owns the rclone config).
#    The bucket is ${BACKUP_BUCKET_NAME:-homelab-backup}; read it, do not assume.
BUCKET=$(docker exec warded-backup printenv BACKUP_BUCKET_NAME)
docker exec warded-backup rclone lsf "r2:${BUCKET}/warded/" \
  | grep '\.sqlite3\.gz$' | sort | tail -3
```

Expect a fresh 03:15 ICT archive (uploaded by about 03:30) and an `Up` container. The
newest object's timestamp from `rclone lsl` is the proof; an empty `docker logs` after
a container restart is not a failure. The sidecar names archives
`warded-YYYYMMDD.sqlite3.gz` (compose `stamp=$(date +%Y%m%d)`) and deletes its local
copy after upload, so it must be fetched back for the restore. Budget ~1 GB free on
`<staging-host>`: the live database is a few hundred MB (measured ~335 MB on
2026-12-15) and gzip plus the restored copy both need disk.

Restore the newest archive into a scratch directory (never over the live database).
The download runs inside `warded-backup`, so no host-side `rclone` config is needed:

```bash
NEWEST=warded-YYYYMMDD.sqlite3.gz   # the newest name from step 2
docker exec warded-backup rclone copyto \
  "r2:${BUCKET}/warded/$NEWEST" "/backup/$NEWEST"
docker cp "warded-backup:/backup/$NEWEST" "$NEWEST"
docker exec warded-backup rm -f "/backup/$NEWEST"

mkdir -p ~/restore && gunzip -c "$NEWEST" > ~/restore/camera-view.db
sqlite3 ~/restore/camera-view.db 'PRAGMA integrity_check;'                      # expect: ok
sqlite3 ~/restore/camera-view.db 'SELECT COUNT(*) FROM camera_verdicts;'
sqlite3 ~/restore/camera-view.db 'SELECT MAX(observed_at) FROM hotset_verdict_history_v2;'
```

The database tables are `camera_verdicts` and `hotset_verdict_history_v2`
(migration `0017` retired the v1 history tables, so a missing
`hotset_verdict_history` is expected, not a failure). Record the integrity
output, the row count and the newest `observed_at`.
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

Scope: the drill seeds its own WAL-mode primary and snapshots it, so it proves
the archive/restore mechanism end to end. Section 5 proves the real staging
archive. Do not present the drill alone as proof that production data survives a
restore.

## 7. Exit criteria

| # | Artifact | Pass condition |
| :--- | :------- | :------------- |
| 1 | Smoke JSON | exit 0 before the window starts |
| 2 | Soak probe JSONs | every run exit 0; final artifact `ready`, ratio >= 0.95, p95 < 250 ms, `model_loaded=true`, non-loopback targets |
| 3 | `docker stats` samples | cover the window; no sustained saturation |
| 4 | Backup evidence | 03:15 ICT archive in `r2:<bucket>/warded/`; restore `integrity_check=ok`; row count and `MAX(observed_at)` recorded |
| 5 | Failover drill JSON | `status=pass`, row parity, `zero_data_loss=true` |

Stop conditions — do not open the evidence PR if any occurred: a soak run
exited 1 without a documented deployment fix and a restarted window; the
restore check failed; the drill failed; the model was unloaded at any point; an
artifact was edited by hand. Record the failure on #581 and wait for the
maintainer's call.

## 8. Evidence packaging

Files for the final evidence PR (targeting `dev`; description must start with
`Refs #581` — this is the preparatory PR, and the final promotion PR carries
`Close #581` after AC4/AC5 are complete. Do not use `Close #581` here because the
default branch is `dev` and merging it would auto-close #581 before promotion and
rollback evidence exist):

- `docs/reports/s20_p1_staging_verification_final.json` plus the per-run
  artifacts (or a listing of them if the PR is too large).
- `docs/reports/s20_p1_staging_failover_drill.json`.
- `docs/reports/s20_p1_staging_docker_stats.csv` (or the CSV pasted inline).
- Backup log excerpt, `rclone` object listing and restore command outputs.
- The deployment digests, the commit under test (`git rev-parse HEAD`) and the
  `/metrics` ingress response code.

Run the gates and paste the real output into the PR:

```bash
python3 tools/ci/check_evidence_integrity.py --file docs/reports/s20_p1_staging_verification_final.json --strict
python3 tools/ci/check_evidence_integrity.py --file docs/reports/s20_p1_staging_failover_drill.json --strict
python3 tools/docs/docs_lint.py
```

Both per-file `--strict` runs must PASS. `--verify-all --strict` is informational:
it re-judges historical artifacts and exits 1 with the same baseline violations it
prints on `dev`, so record that count before the window and require the same count
after. Do not edit Sprint 10 artifacts from this branch. Then hand over to
[s20_p1_canary_promotion.md](s20_p1_canary_promotion.md) — promotion is a
maintainer decision, and the author of the evidence PR cannot merge it (Rule 5).
