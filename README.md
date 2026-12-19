# CAMERA VIEW

<div align="center">

**Ho Chi Minh City Traffic Camera Monitor & Extensible Analytics**  
*Ứng Dụng Xem Camera Giao Thông TP. Hồ Chí Minh & Tính Năng Mở Rộng*

<p align="center">
  <a href="https://github.com/529-studio/projectKV/actions"><img src="https://img.shields.io/badge/CI-passing-2ea44f?logo=github&logoColor=white" alt="CI"></a>
  <a href="https://nextjs.org/"><img src="https://img.shields.io/badge/Next.js-15.5+-000000?logo=nextdotjs&logoColor=white" alt="Next.js"></a>
  <a href="https://www.typescriptlang.org/"><img src="https://img.shields.io/badge/TypeScript-5.0+-3178C6?logo=typescript&logoColor=white" alt="TypeScript"></a>
  <a href="https://tailwindcss.com/"><img src="https://img.shields.io/badge/Tailwind_CSS-3.4+-06B6D4?logo=tailwindcss&logoColor=white" alt="Tailwind CSS"></a>
  <a href="https://www.framer.com/motion/"><img src="https://img.shields.io/badge/Framer_Motion-11+-0055FF?logo=framer&logoColor=white" alt="Framer Motion"></a>
  <a href="https://leafletjs.com/"><img src="https://img.shields.io/badge/Leaflet-1.9+-199900?logo=leaflet&logoColor=white" alt="Leaflet"></a>
  <a href="https://go.dev/"><img src="https://img.shields.io/badge/Go-1.26+-00ADD8?logo=go&logoColor=white" alt="Go"></a>
  <a href="https://sqlite.org/"><img src="https://img.shields.io/badge/SQLite-3-003B57?logo=sqlite&logoColor=white" alt="SQLite"></a>
  <a href="docs/ADR-001-flood-alert-architecture.md#adr-003-sprint-1-scope--live-updates-sse-hot-set-scoped-congestion-colors-phường-based-filter"><img src="https://img.shields.io/badge/SSE-Live_Stream-FFA500?logo=html5&logoColor=white" alt="SSE"></a>
  <a href="https://open-meteo.com/"><img src="https://img.shields.io/badge/Open--Meteo-Weather_API-FF8C00?logo=weatherdotcom&logoColor=white" alt="Open-Meteo"></a>
  <a href="https://www.rainviewer.com/api.html"><img src="https://img.shields.io/badge/RainViewer-Radar_API-0284C7?logo=radar&logoColor=white" alt="RainViewer"></a>
  <a href="https://www.cloudflare.com/developer-platform/r2/"><img src="https://img.shields.io/badge/Cloudflare_R2-Object_Storage-F38020?logo=cloudflare&logoColor=white" alt="Cloudflare R2"></a>
  <a href="https://python.org/"><img src="https://img.shields.io/badge/Python-3.11+-3776AB?logo=python&logoColor=white" alt="Python"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-AGPL--3.0-blue" alt="License"></a>
</p>

[English](README.md#english) &nbsp;•&nbsp; [Tiếng Việt](README.vi.md)

<br />
<br />

<p align="center">
  <img src="apps/web/public/warded-dockUI.jpg" alt="Warded Traffic Camera Monitor - Multi-Camera Corridor Dock UI" width="100%">
</p>
<p align="center">
  <em>Multi-Camera Corridor Tracking Dock & Map Explorer</em>
</p>

<br />

<p align="center">
  <img src="apps/web/public/warded-camera.jpg" alt="Warded Traffic Camera Monitor - Live Camera Inspection View" width="100%">
</p>
<p align="center">
  <em>Live Camera Snapshot Modal with Traffic Verdict & Pin Control</em>
</p>

</div>

---

# English

> **Ho Chi Minh City traffic camera viewer and explorer optimized for low latency, clean monochromatic high-contrast UI, chained hierarchical filtering, multi-camera pin dock, and extensible modular architecture — extending toward real-time computer vision and flood alerting.**

The system is organized as a **clean monorepo**, decoupling the Web Client (`apps/web`) from a Go backend (`services/go-server`), with a separate Python service (`services/cv-engine`) for model inference. See [`docs/ADR-001-flood-alert-architecture.md`](docs/ADR-001-flood-alert-architecture.md) for architecture rationale.

## 1. Project Directory Structure (Monorepo)

```
hcm-traffic-cameras/
│
├── apps/
│   └── web/                           # [FRONTEND] Next.js App Router Client (@camera-view/web)
│       ├── src/
│       │   ├── app/                   # App Router pages & layout
│       │   ├── components/            # Leaflet map, docked tracking UI, modals, legends
│       │   ├── hooks/                 # useCameras, useTraffic (SSE EventSource)
│       │   └── config/                # API endpoints, map constants
│       ├── tailwind.config.ts         # Tailwind CSS styling
│       └── package.json
│
├── services/
│   ├── go-server/                     # [BACKEND — Go] Single static binary (Gin + SQLite + R2 Storage)
│   │   ├── cmd/
│   │   │   ├── server/
│   │   │   │   ├── main.go
│   │   │   │   ├── adapters.go
│   │   │   │   ├── jobs.go
│   │   │   │   └── routes.go
│   │   │   ├── notify-preview/main.go
│   │   │   ├── sync-proofs/main.go
│   │   │   └── verify-r2/main.go
│   │   └── internal/
│   │       ├── live/                  # Server-Sent Events (SSE) hub & live stream endpoint
│   │       ├── camera/                # Camera catalog, Phường indexing, query endpoints
│   │       ├── proxycache/            # Snapshot reverse-proxy + in-memory TTL cache
│   │       ├── hotset/                # Hot Set Pool scheduler (see ADR-001 §2)
│   │       ├── storage/               # Pluggable object storage (LocalStorage & Cloudflare R2)
│   │       ├── archiver/              # Snapshot proof archiver with ICT (UTC+7) timezone standard
│   │       ├── harvester/             # Autonomous dual-trigger poller, label generator & R2 streamer
│   │       ├── notify/                # Notification Adapter: Telegram / Zalo / WebPush / SMS
│   │       ├── store/                 # SQLite (pure Go, no cgo) — subscriptions, dedupe, verdicts
│   │       └── tilecache/             # Offline/local map tile proxy and caching
│   │
│   └── cv-engine/                     # [ML PLANE — Python] ONNX Runtime CPU inference worker
│       └── server.py                  # /predict v2; test_server.py and Dockerfile pin the contract
│
├── tools/
│   ├── harvester/                     # [HARVESTER] 24/7 autonomous soak & frame capture daemon
│   │   └── service.py                 # 5-minute Hot Set harvester with WAL & soak telemetry (S11-T2)
│   ├── eval/                          # [EVALUATION] Ground-truth benchmarks & label curation
│   │   ├── ingest_proof_archive.py    # Proof archive replay & honest history populator (S11-T2)
│   │   ├── auto_harvest.py            # Standalone automated frame harvester & Draft-07 labeler CLI
│   │   ├── eval_detection.py          # Detection gate report: mAP50, severity F1, ECE
│   │   ├── export_yolo_detect.py      # ONNX export & verification for the serving graph
│   │   ├── calibrate_camera_thresholds.py # Per-camera allowlist & severity thresholds
│   │   ├── label_curator.py           # Taxonomy curation and legacy label cleansing
│   │   └── benchmark.py               # Traffic & flood accuracy evaluation harness
│   ├── train/                         # [OFF-BOX TRAINING] YOLOv8n detect pipeline (Issue #608 P4)
│   │   └── train_yolov8_detect.py     # Off-box YOLOv8n detect training at 640 px
│   ├── storage/                       # [OBJECT STORAGE] Cloudflare R2 verification tooling
│   │   └── verify_r2.py               # Boto3 / R2 connectivity verification script
│   ├── geo-enrich/                    # [GEO ENRICHMENT] Batch Phường point-in-polygon tool
│   │   ├── enrich.py                  # CLI enrichment script (Ray casting / Shapely)
│   │   └── data/                      # GeoJSON boundary polygons
│   └── crawler/                       # [DATA CRAWLER]
│       └── get_all_cameras.js         # Fetch camera dataset from official DOT portal
│
├── scripts/
│   └── verify_staging_telegram.sh     # Ops pre-flight: live staging Telegram flood alert verification (Issue #246)
│
├── docs/
│   ├── SYSTEM_DESIGN.md               # Original caching & CV roadmap design
│   ├── GO_BACKEND_ARCHITECTURE.md     # Go backend service layout and runtime model
│   ├── ADR-001-flood-alert-architecture.md   # Flood-alert feasibility, Go migration & Sprint 1 scope
│   └── labeling_guidelines.md         # Label schema and annotation rules
│
├── cameras_all.json                   # Base traffic camera catalog dataset
├── cameras_enriched.json              # Enriched camera catalog with phuong_id / phuong_name
├── Makefile                           # Unified orchestration commands
├── LICENSE                            # GNU Affero General Public License v3.0
└── README.md                          # Project documentation
```

## 2. Quick Start

### 2.1. Basic Mode (UI & Backend without Local Model Inference)
Suitable for rapid UI development, offline testing, or lightweight exploration:

```bash
# Install dependencies (Go modules + frontend, first time only)
make install

# Launch Go backend (:3000) and Next.js frontend dev server (:3001) concurrently
make dev-all

# Or run the Go backend only (Port 3000) - Serves both API and Web Frontend
make dev-go

# (Optional) Run standalone static server for Frontend (Port 3001)
make dev-web

# Crawl & update camera dataset from official DOT portal
make crawl
```

### 2.2. Full-Stack with Local ONNX Model Inference (Recommended)
To run real AI vehicle detection locally using self-hosted ONNX Runtime (`yolov8n.onnx`):

```bash
# Step 1: Place yolov8n.onnx under ./models, then start the CV Engine container (port 8000)
make dev-model
# (Equivalent to: docker compose -f docker-compose.local.yml up -d)

# Step 2: Ensure .env is configured for local ONNX inference:
# ANALYZER=onnx
# CV_ENGINE_URL=http://localhost:8000

# Step 3: Launch Go Backend (:3000) and Next.js Frontend (:3001)
make dev-all
```

#### Service Endpoints & Verification Matrix

| Service | Port | Endpoint URL | Verification Check |
|---|:---:|---|---|
| **Web Map Explorer** | `3001` | http://localhost:3001 | Interactive Leaflet map, corridor dock |
| **Collaborative Labeler** | `3001` | http://localhost:3001/labeler | Snapshot labeling tool with review filters, partition cache, and editable polygon overlays (ADR-011 D1) |
| **Go Backend API** | `3000` | http://localhost:3000 | Core Gin HTTP REST server |
| **Subscription API** | `3000` | http://localhost:3000/api/subscriptions | `POST`, `GET`, `DELETE` flood alert subscriptions |
| **Swagger UI** | `3000` | http://localhost:3000/swagger/index.html | Interactive OpenAPI documentation |
| **Backend Health** | `3000` | http://localhost:3000/health | Readiness (503 if unhealthy); `/healthz` liveness, always 200 |
| **Metrics Endpoint** | `3000` | http://localhost:3000/metrics | OpenMetrics exposition: HTTP request/latency histograms, uptime, corridor and camera state, Hot Set and harvester health, CV frame-dedup counters. Production requires the caller to be in `METRICS_ALLOWED_CIDRS` or to present `METRICS_AUTH_TOKEN` |
| **CV Inference Engine** | `8000` | http://localhost:8000/healthz | Returns `{"status":"healthy","service":"cv-engine","model_loaded":true,...}` |
| **CV Engine Metrics** | `8000` | http://localhost:8000/metrics | Queue depth, in-flight, shed and processed counters, `cv_model_loaded`, adaptive-downscale state |

> [!NOTE]
> `make dev-all` launches the Go backend and Next.js dev server. Expects the `warded-model` container running with `ANALYZER=onnx`.
>
> The compose default graph is still the stock COCO `yolov8n.onnx`. The four-class P4 detector (`cv_detect_vn_640.pt`, exported with `make export-detect`) is trained and evaluated out-of-tree; its weights are not committed and it is **not** the serving default. The P4 gate is `BLOCKED` on teacher pre-labels and the per-camera allowlist is empty. See [ADR-014](docs/ADR-014-perception-honesty-reset.md).

### 2.3. Detection Dataset & Model Training Workflow

Issue #608 fixed the perception scope: one ONNX Runtime CPU runtime, one YOLOv8n
detect graph at 640 px, four classes (motorcycle, car, bus, truck), one output
(traffic severity, counts, confidence, quality flags). Segmentation, monocular
depth, hazard levels, directional capacity/PCU and forecast are retired; a frame
the detector cannot measure is `UNKNOWN`, never `CLEAR`. Dataset spec:
[`docs/cv-detection-dataset-v1.md`](docs/cv-detection-dataset-v1.md).

#### Step 1: Harvest, Split & Label
```bash
# Real traffic-camera frames from the R2 proof archive
make collect-detect-frames

# Grouped (camera, local date) train/val/test splits, so one camera cannot leak
make build-detect-dataset

# COCO-640 teacher pre-labels, with the provenance of every label file recorded
make prelabel-detect

# Import human-reviewed boxes (a human action: both arguments are required)
make import-detect-labels DETECT_REVIEW_DIR=... DETECT_REVIEWER=...
```
Rain or darkness never turns into a `CLEAR` label. The labeler at
`http://localhost:3001/labeler` handles review; detail in
[`docs/cv-detection-dataset-v1.md`](docs/cv-detection-dataset-v1.md).

#### Step 2: Train & Export
```bash
# Fine-tune YOLOv8n at 640 px on the four classes (off-box)
make train-detect

# Export + verify the static 640 ONNX graph the engine loads
make export-detect
```

#### Step 3: Gate & Deploy
```bash
# Score the held-out split and fail the gate below threshold
make eval-detect

# Fit per-camera severity thresholds (evidence only, not a serving policy)
make calibrate-detect-thresholds
```
Gate: motorcycle/car mAP50 >= 0.65, bus/truck >= 0.50, severity macro F1 >= 0.60,
CONGESTED recall >= 0.60, ECE <= 0.10. Teacher pre-labels produce `BLOCKED`, so the
gate stays unsigned until validation labels are human-reviewed. Cameras outside the
allowlist keep `UNKNOWN`.

### 2.4. Verification & Evidence Integrity Gates

* **Evidence Integrity Gate**: Run `make evidence-lint` (`tools/ci/check_evidence_integrity.py`) and `make test-ci` to enforce anti-spoofing, temporal invariants, and synthetic data prohibition across all release artifacts (ADR-013 D1).
* **Database Backup & Recovery**: `warded-backup` archives daily at 03:15 `Asia/Ho_Chi_Minh` with a WAL-safe `sqlite3 VACUUM INTO` snapshot, gzipped and uploaded to `r2:homelab-backup/warded/` (7d retention). `sqlite3 .backup` is prohibited: it restarts on every source write and never converged on the 5400 RPM disk. See [`docs/runbooks/sqlite_backup_restore.md`](docs/runbooks/sqlite_backup_restore.md).

## 3. Key Highlights

*   **Monochromatic & Intuitive Interface**: Minimalist high-contrast design using black, dark gray, and white tones.
*   **Bilingual i18n Support**: Instant switching between Vietnamese (`vi`, default) and English (`en`), persisted across sessions.
*   **Dark Basemap & Severity Clusters**: The tile proxy darkens cached OSM tiles; below zoom 14 cameras collapse into count badges that bubble up the worst traffic severity.
*   **Map Clutter Hygiene & Offline Camera Filtering**: Hides offline or no-signal cameras by default, with a header counter and a toggle.
*   **Chained Deep Filter**: Multi-tier faceted filtering — *Zone* ➔ *Road / Corridor* ➔ *Intersection / Node*.
*   **Real-Time Arterial Severity Coloring**: Styles Hot Set markers from 30s ONNX detect severity (clear, moderate, heavy, congested) with legend and tooltip counts; unmeasurable frames render `UNKNOWN` instead of a fabricated green.
*   **Calibrated Doppler Rain Radar (S8-T1)**: RainViewer reflectivity at Zoom 8, hexagon quorum, and ground-camera cross-validation.
*   **Multi-Camera Corridor Tracking Dock**: Pin cameras into the bottom tracking dock with synchronized snapshot refresh.
*   **Human-in-the-Loop Flood Reporting (S8-T7)**: Commuter flood reports stream to the map and hex aggregators with amber markers, 15m TTL and multi-reporter escalation.
*   **On-Demand VLM Flood Verification**: Chokepoint frames go to the multimodal model only when requested; depth/hazard bands are not produced by the detector pipeline.
*   **Responsive Layout (100dvh)**: Desktop, tablet and mobile, with collapsible legend and bottom-sheet drawer.
*   **Go Backend**: Single static binary, no runtime dependency install, in-memory + SQLite state, goroutine-based Hot Set scheduler.
*   **Cloudflare R2 Object Storage**: S3-compatible storage (`warded-proofs`) for snapshot proofs, distributed via edge CDN for team labeling workflows.

### Microservice Architecture & Host Topology

| Service | Technology | Port | Host & Node Role | Primary Responsibilities |
|---|---|:---:|---|---|
| **Web Client** (`apps/web`) | Next.js 15, React 18, Tailwind CSS, Leaflet | `3001` | `edge host` | Map visualization, discrete camera marker dots, H3 hex overlays, horizontal corridor dock, bilingual UI (`vi` / `en`). |
| **Backend API** (`services/go-server`) | Go 1.26, Gin, SQLite (WAL mode) | `3000` | `edge host` | Snapshot proxy cache, camera catalog, hotset scheduler, flood report archiver, severity history, SSE stream, R2 storage. |
| **CV Engine** (`services/cv-engine`) | Python 3.11, ThreadingHTTPServer, ONNX Runtime CPUExecutionProvider, YOLOv8n detect ONNX | `8000` | `desk-srv-02` (`warded-model` Stack 40) | Vehicle detection, class counts, quality flags, traffic severity or `UNKNOWN` (`POST /predict` v2), `GET /healthz`. |
| **Storage** | Cloudflare R2, AWS Signature V4 | `443` | Cloudflare R2 (private bucket) | S3-compatible snapshot proof repository (`warded-proofs`), Vietnam ICT (`UTC+7`) key hierarchy (`YYYY-MM-DD/<camera_id>/<unix_ts>_<reason>.jpg`). Frames reach clients only through the authenticated `GET /api/archiver/snapshots/raw` route; the bucket has no public URL. |

### Tech Stack & Core Libraries

| Layer | Technologies | Purpose |
|---|---|---|
| **Frontend** | [Next.js 15.5+](https://nextjs.org/), [TypeScript 5](https://www.typescriptlang.org/), [Tailwind CSS 3.4](https://tailwindcss.com/), [Framer Motion](https://www.framer.com/motion/), [Leaflet](https://leafletjs.com/) | App Router client, responsive UI, interactive GIS map |
| **Backend** | [Go 1.26+](https://go.dev/), [Gin](https://gin-gonic.com/), [SQLite 3](https://sqlite.org/), [SSE](docs/ADR-001-flood-alert-architecture.md#adr-003-sprint-1-scope--live-updates-sse-hot-set-scoped-congestion-colors-phường-based-filter) | Single static binary, proxy caching, Hot Set scheduler, live streams |
| **Cloud Storage** | [Cloudflare R2](https://www.cloudflare.com/developer-platform/r2/), [AWS SDK v2 (Go)](https://github.com/aws/aws-sdk-go-v2) | S3-compatible snapshot proofs (`warded-proofs`), public edge delivery |
| **Computer Vision** | [Python 3.11+](https://python.org/), [ONNX Runtime](https://onnxruntime.ai/) | Single CPU inference path (`CPUExecutionProvider`) for YOLOv8n detect; training tooling is off-box |
| **Weather & Radar** | [Open-Meteo](https://open-meteo.com/), [RainViewer API](https://www.rainviewer.com/api.html) | Real-time rainfall metrics and composite Doppler radar reflectivity tiles |
| **Tooling & Ops** | [GitHub Actions](https://github.com/features/actions), [AGPLv3](LICENSE), [Shapely](tools/geo-enrich) | CI/CD, golangci-lint, boundary enrichment |

### Configuration Reference

#### Backend Service (`services/go-server`)

| Variable | Default Value | Description |
|---|---|---|
| `PORT` | `3000` | HTTP service port |
| `STORAGE_DRIVER` | `local` | Storage driver (`local` for disk or `r2` / `s3` for Cloudflare R2) |
| `STORAGE_LOCAL_ROOT` | `./data/proofs` | Root directory for local snapshot archiving |
| `R2_ACCOUNT_ID` | `<your-account-id>` | Cloudflare Account Identifier |
| `R2_ENDPOINT` | `https://<account_id>.r2.cloudflarestorage.com` | Base S3 API endpoint for Cloudflare R2 |
| `R2_BUCKET_NAME` | `warded-proofs` | Object storage bucket name |
| `R2_REGION` | `auto` | R2 signing region |
| `CV_ENGINE_URL` | `http://localhost:8000` | URL of self-hosted CV inference worker |
| `ANALYZER` | `none` | Traffic analyzer (`none`, `mock`, `vlm`, `onnx`) |
| `SNAPSHOT_UPSTREAM_BASE_URL` | *(required)* | DOT upstream image snapshot endpoint |
| `MAP_TILE_UPSTREAM_URL` | `https://tile.openstreetmap.org` | Proxy upstream (`{s}`/`{r}` expanded); CARTO opt-in |
| `MAP_TILE_API_KEY` | `""` | Optional upstream key; never commit |
| `MAP_TILE_DARKEN` | `1` | Server-side dark render before caching |
| `TELEGRAM_BOT_TOKEN` | `""` | Bot API token; empty keeps dispatch in simulation mode |
| `TELEGRAM_BOT_USERNAME` | `""` | Public bot handle for deep links; empty disables the webhook |
| `TELEGRAM_WEBHOOK_SECRET` | `""` | Webhook secret (`openssl rand -hex 32`); empty disables the webhook |
| `TELEGRAM_DEBOUNCE_MINUTES` | `30` | Per-chokepoint anti-spam debounce window (minutes) |
| `HARVESTER_ENABLED` | `false` | Enable background dual-trigger scheduled & rain harvester |
| `HARVESTER_SCHEDULE_HOURS` | `7,12,17` | Daily peak harvest schedule in ICT (UTC+7, e.g. `07:30,12:00,17:30`) |
| `HARVESTER_RAIN_COOLDOWN_MINUTES` | `60` | Sliding window cooldown for rain watcher triggers (in minutes) |
| `HARVESTER_CONCURRENCY` | `15` | Worker pool concurrency for frame ingestion & R2 streaming |
| `HARVESTER_CATCHUP_MINUTES` | `120` | Boot-time catch-up for missed slots (0 disables) |
| `BACKUP_BUCKET_NAME` | `homelab-backup` | R2 backup bucket (prefix `warded/`) |
| `BACKUP_KEEP_DAYS` | `7` | Retention days (`rclone delete`) |
| `BACKUP_CPU_LIMIT` / `BACKUP_MEMORY_LIMIT` | `0.10` / `128M` | Backup sidecar cgroup limits |

#### CV Model Service (`services/cv-engine`)

| Parameter | Configuration | Description |
|---|---|---|
| **Host** | `desk-srv-02` | Local CV inference node; Portainer Stack 40 (`warded-cv-local`), reached on `core-network` as `http://warded-model:8000` |
| **Model Runtime** | ONNX Runtime 1.19.2 `CPUExecutionProvider` | `yolov8n.onnx` mounted read-only at `/app/models` |
| **Input Resolution** | 640 code default (320/416/640) | A static graph always runs at its baked shape |
| **Camera Policy** | `CV_CAMERA_POLICY` (unset) | Calibrated allowlist + per-camera count cutoffs (`configs/cv_camera_policy.yaml`); unlisted cameras return `UNKNOWN` |
| **Resource Caps** | `docker-compose.cv.yml` | Local CPU stack: 1.00 vCPU / 512 MB, 320 px static graph, ORT 1 thread, no published host port |
| **API Endpoints** | `POST /predict`, `GET /healthz`, `GET /health`, `GET /info` | JPEG prediction; `/healthz` returns 200; `/info` reports compiled geometry |

Operations: [Inference Capacity](docs/runbooks/inference_worker_capacity.md), [Operational Alerting](docs/runbooks/operational_alerting.md).

#### Operational Verification: Staging Telegram Flood Alerts

Subscriptions, the `verify_staging_telegram.sh` pre-flight and the fail-closed
webhook gate are documented in
[`docs/runbooks/telegram_staging_verification.md`](docs/runbooks/telegram_staging_verification.md).

## 4. Next Evolution Steps

Architecture decisions:
**[`docs/SYSTEM_DESIGN.md`](docs/SYSTEM_DESIGN.md)** — caching and CV roadmap
**[`docs/ADR-001-flood-alert-architecture.md`](docs/ADR-001-flood-alert-architecture.md)** — flood-alert feasibility, channels, Go backend migration (ADR-002)
**[`docs/cv-detection-dataset-v1.md`](docs/cv-detection-dataset-v1.md)** — detection dataset, training, gate and per-camera allowlist (Issue #608)

## License

This project is licensed under the **GNU Affero General Public License v3.0**
(AGPL-3.0). See [`LICENSE`](LICENSE) for the full text.

AGPL-3.0 is a copyleft license with a network clause: if you run a modified
version of this software as a network service, you must make the corresponding
source code available to the users of that service. Self-hosting an unmodified
copy requires no additional obligation.

- Contributions are accepted under the same license, see [`CONTRIBUTING.md`](CONTRIBUTING.md).
- Security reports follow [`SECURITY.md`](SECURITY.md).

