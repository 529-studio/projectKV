# Metrics Endpoints and Optional Dashboard Contract

This document describes the metrics endpoints exposed by the production services and the
Grafana dashboard template that exists as an optional off-host visualization. No
Prometheus, Grafana, or Loki runs on the staging cluster; section 3 records why. Release
evidence is collected from the endpoints themselves, not from dashboard screenshots, and
the dashboard is not a release gate.

## 1. Endpoints

| Service | Endpoint | Port Source |
| :------ | :------- | :---------- |
| `warded-backend` (Go) | `GET /metrics` | `docker-compose.stg.yml` → `PORT=${BE_PORT:-3000}` |
| `warded-cv-engine` (ONNX Runtime CPU) | `GET /metrics`, `GET /healthz` | `docker-compose.cv.yml` → `PORT=8000` |

The backend listens on **3000**, not 8080. Any scrape configuration or dashboard link that
still references `warded-backend:8080` will silently scrape nothing.

## 2. Access Control in Production

The gate lives in `services/go-server/internal/metrics/handler.go`:

- Every `APP_ENV` other than `production` serves `/metrics` openly.
- With `APP_ENV=production`, the endpoint answers `403` unless the client IP falls inside
  one of `METRICS_ALLOWED_CIDRS` (plural), **or** the request carries
  `Authorization: Bearer $METRICS_AUTH_TOKEN`.

Configuration (parsed in `services/go-server/internal/config/config.go`):

| Env var | Meaning |
| :------ | :------ |
| `METRICS_ALLOWED_CIDRS` | Comma-separated CIDR allowlist. The singular `METRICS_ALLOWED_CIDR` is not read and silently does nothing. |
| `METRICS_AUTH_TOKEN` | Bearer token accepted by `/metrics`; falls back to `DEV_ACCESS_TOKEN` when unset. |

`DefaultAllowedCIDRs` in `handler.go` only covers IPv4/IPv6 loopback and RFC 1918
private ranges:

```
127.0.0.0/8, ::1/128, 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16
```

A scraper running off-host over Tailscale is **not** covered: Tailscale peers use CGNAT
`<tailnet-cgnat-cidr>` (RFC 6598). Either add that range explicitly, or use bearer token
auth (recommended when the metrics listener is reachable from the tailnet):

```yaml
environment:
  - APP_ENV=production
  - METRICS_ALLOWED_CIDRS=10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,<tailnet-cgnat-cidr>
  - METRICS_AUTH_TOKEN=<your-metrics-token>
```

Matching Prometheus side (token read from a file, never inlined into the config):

```yaml
  - job_name: 'warded-backend'
    authorization:
      type: Bearer
      credentials_file: /etc/prometheus/metrics_token
```

The CV engine `/metrics` endpoint has no authentication gate of its own; keep it on
`core-network` and do not publish port 8000 beyond that network.

**Warning**: Secrets (`METRICS_AUTH_TOKEN`, `DEV_ACCESS_TOKEN`) must never appear in git
history, `.env` files committed to the repo, or screenshots. Use `.env.example` placeholders
only.

## 3. Deployment Posture: No Collector on Staging

There is no Prometheus, Grafana, or Loki running on the staging cluster. This is
intentional. The staging host class documented in ADR-004 is Celeron-based with 8 GB RAM
and a 5400 RPM disk, and the application stack is capped at ~1.35 CPU / 960 MB on staging
plus 2 CPU / 2 GB on the CV host. Prior work removed components instead of adding them:
#629 removed the local model fallback, #636 retired the INT8/edge tooling, #614 slimmed
the web app, and the streaming replication sidecar was replaced by the daily R2 backup.
The SQLite `VACUUM INTO` backup runs daily on that same disk; a collector writing its own
WAL and compacting would contend for the I/O path the backup depends on.

If a dashboard is needed, run a short-lived Prometheus/Grafana instance **off-host**
(single binary with short retention or an external managed service), point it at the
endpoints above, capture what you need, and tear it down. Do not place monitoring
infrastructure on the host being measured.

## 4. Dashboard Template Status

File: `docs/ops/grafana/projectkv-operations-dashboard.json`

Template variable: `DS_PROMETHEUS` (Prometheus datasource UID).

The JSON defines 8 panels. Three panels reference metrics that are **dead** (always 0
or missing):

| Panel | Metric | Status | Reason |
| :---- | :----- | :----- | :----- |
| Litestream Replication Lag | `warded_litestream_lag_seconds` | Dead | Litestream removed; replaced by R2 backup at 03:15 |
| Snapshot Ingestion Queue Depth | `warded_ingest_queue_depth` | Dead | Metric registered but never populated |
| CV Engine Inference Latency | `warded_cv_inference_latency_ms` | Dead | Gauge registered in code but `Set` never called |

The remaining 5 panels (`warded_corridor_active_count`, `warded_camera_offline_count`,
`warded_uptime_seconds`, `rate(warded_http_requests_total[5m])`,
`histogram_quantile(0.95, rate(warded_http_request_duration_seconds_bucket[5m]))`)
do populate from live metrics.

**Real operational metrics currently missing from the dashboard** (not visualized at all):

- `warded_hotset_degraded_cameras_total`
- `warded_hotset_camera_breaker_skips_total`
- `warded_hotset_stale_fallbacks_total`
- `warded_harvester_degraded_cameras_total`
- `warded_harvester_breaker_skips_total`
- `warded_cv_frame_dedup_skips_total`

**Recommendation**: Before using this dashboard for operational work, update the JSON to
remove or replace the three dead panels and add the six missing operational metrics.
Do not advertise "8 panels" as a health signal; three are permanently zero.

## 5. Release Evidence Without a Collector

Release evidence does not use dashboard screenshots. The gate is:

1. **Text scrape of `/metrics` from a non-loopback address** (proves CIDR/bearer config).
2. **Artifact JSON** from `tools/ops/verify_release_readiness.py` (records UTC window,
   p50/p90/p95/p99 latency, HTTP status and `X-CV-Reject-Reason` distributions,
   provenance metadata).
3. **`docker stats`** captured throughout the soak window (CPU, memory, I/O).
4. **Backup restore + failover drill** (`tools/dr/failover_drill.sh --report-json ...`).

The backend publishes no host port (`docker-compose.stg.yml` declares no `ports:`), so a
scrape must originate inside `core-network`: either `docker exec` into the backend
container, or run the probe in a container joined to `core-network`. The CV engine is on a
separate host and is addressed by its tailnet name.

Example commands (replace placeholders; do not commit real tokens):

```bash
# In-network scrape with bearer token, from a container joined to core-network
curl -H "Authorization: Bearer <METRICS_AUTH_TOKEN>" \
  http://warded-backend:3000/metrics | head

# Release readiness artifact (run on <staging-host> or in core-network)
python3 tools/ops/verify_release_readiness.py --environment staging \
  --backend-url http://warded-backend:3000 \
  --cv-url http://<cv-engine-host>:8000 \
  --output-json /tmp/release_readiness.json

# Resource usage during soak
docker stats --no-stream --format "table {{.Name}}\t{{.CPUPerc}}\t{{.MemUsage}}\t{{.NetIO}}\t{{.BlockIO}}"

# Failover drill
bash tools/dr/failover_drill.sh --report-json /tmp/dr_report.json
```

The probe (`tools/ops/verify_release_readiness.py`) no longer treats dashboard parity as
a readiness condition. It checks: backend `/metrics` non-empty, CV `/healthz` and
`model_loaded`, success ratio (default ≥ 0.95), p95 over successful responses, and a
non-loopback guard for staging.