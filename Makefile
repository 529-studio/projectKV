-include .env
export

.PHONY: all dev-all dev-node dev-web crawl help install setup-hooks dev-go dev-cv dev-model dev-api build-go test-go test-model lint-go swagger geo-enrich test-enrich normalize-roads curate-hotset hex-polygons docs-lint test-docs evidence-lint lint-deploy test-ci test-eval test-harvester benchmark-mock benchmark-real smoke-eval collect-frames dataset-progress r2-setup r2-ls r2-size auto-harvest batch-auto-label ingest-proofs sprint-close test-deploy restore-drill cull-dead-cameras test-cull-cameras train-detect export-detect eval-detect calibrate-cameras test-detect

# Detection training defaults (Issue #608 P4). One model, one runtime:
#   make train-detect EPOCHS=150 DET_DATA=data/detect/dataset.yaml
EPOCHS ?= 150
SEED ?= 42
DET_DIR ?= data/detect
DET_SPLIT ?= val
DET_DATA ?= $(DET_DIR)/dataset.yaml
DET_CHECKPOINT ?= yolov8n.pt
DET_WEIGHTS ?= runs/detect/train/weights/best.pt
DET_ONNX ?= models/yolov8n.onnx
DET_PYTHON ?= $(shell if [ -f .venv-detect/bin/python3 ]; then echo .venv-detect/bin/python3; else echo python3; fi)
CAMERA_POLICY ?= configs/cv_camera_policy.yaml
CV_EVAL_REPORT ?= docs/reports/cv_detection_eval.md
CV_EVAL_JSON ?= docs/reports/cv_detection_eval.json

# SQLite daily-backup restore drill (Issue #442, retargeted at the .backup
# archives in the Phase 3 migration). `auto` restores the newest
# `r2:<bucket>/warded/warded-*.sqlite3.gz` when rclone and its
# RCLONE_CONFIG_R2_* environment are configured; otherwise it prints
# `[INFO] live drill skipped: <reason>` and drills a hermetic snapshot instead.
# Force one path with:
#   make restore-drill RESTORE_DRILL_MODE=hermetic
#   make restore-drill RESTORE_DRILL_MODE=live
RESTORE_DRILL_MODE ?= auto
RESTORE_DRILL_OUT ?= docs/reports/sqlite_backup_drill_summary.json
RESTORE_DRILL_BUCKET ?= $(if $(BACKUP_BUCKET_NAME),$(BACKUP_BUCKET_NAME),homelab-backup)

help:
	@echo "========================================================"
	@echo "           CAMERA VIEW - MONOREPO COMMANDS             "
	@echo "========================================================"
	@echo "  make dev-all         - Run full system (Go Backend & Frontend)"
	@echo "  make dev-go          - Run Go Gin backend server (port 3000)"
	@echo "  make dev-web         - Run static server for Frontend (apps/web - port 3001)"
	@echo "  make build-go        - Compile standalone Go backend binary"
	@echo "  make test-go         - Run Go test suite"
	@echo "  make test-model      - Run CV Engine Python unit test suite"
	@echo "  make dev-cv          - Run Python cv-engine inference server (port 8000)"
	@echo "  make dev-model       - Run ONNX Runtime cv-engine via local Docker Compose (port 8000)"
	@echo "  make lint-go         - Run Go linter"
	@echo "  make swagger         - Regenerate Swagger API documentation"
	@echo "  make install         - Install dependencies & activate git hooks"
	@echo "  make setup-hooks     - Activate git pre-push hook (blocks direct push to main/dev)"
	@echo "  make train-detect    - Fine-tune YOLOv8n detect on data/detect (Issue #608 P4)"
	@echo "  make export-detect   - Export+verify a 640 px detect checkpoint to ONNX (DET_WEIGHTS)"
	@echo "  make eval-detect     - Score the engine against labeled frames and write the gate report"
	@echo "  make calibrate-cameras - Fit severity thresholds and the per-camera allowlist (CAMERA_POLICY)"
	@echo "  make test-detect     - Run unit tests for the detect training/eval toolchain"
	@echo "  make auto-harvest    - Run automated frame harvester CLI (S7-T7c)"
	@echo "  make batch-auto-label - Auto-label raw archiver snapshots via the cv-engine"
	@echo "  make crawl           - Update camera dataset from traffic portal"
	@echo "  make geo-enrich      - Run batch Phường point-in-polygon enrichment"
	@echo "  make normalize-roads - Run road name normalization (road_key)"
	@echo "  make curate-hotset   - Curate Hot Set vehicle-detection camera list (S2)"
	@echo "  make hex-polygons    - Precompute H3 hex polygon boundaries"
	@echo "  make test-enrich     - Run unit tests for geo-enrich tool"
	@echo "  make docs-lint       - Enforce the context budget, ADR numbers, links and prose rules"
	@echo "  make test-docs       - Run unit tests for the docs-lint gate"
	@echo "  make evidence-lint   - Enforce evidence integrity, temporal invariants and anti-spoofing"
	@echo "  make lint-deploy     - Lint and validate deployment manifests and invariants (S12-T1)"
	@echo "  make test-ci         - Run unit tests for evidence integrity gate"
	@echo "  make test-deploy     - Run unit tests for the deploy lint and restore drill (S14-T2)"
	@echo "  make restore-drill   - Restore a warded-YYYYMMDD.sqlite3.gz backup and verify RTO/RPO"
	@echo "  make test-eval       - Run unit tests for eval benchmark harness"
	@echo "  make benchmark-mock  - Run AI benchmark harness in mock mode"
	@echo "  make benchmark-real  - Run AI benchmark harness against the live cv-engine (T4)"
	@echo "  make smoke-eval      - Run known-state smoke camera verification (mock dry-run)"
	@echo "  make collect-frames  - Fetch real camera frames from Hot Set into data/proofs"
	@echo "  make dataset-progress - Audit evaluation dataset composition progress (T3 / D6)"
	@echo "  make r2-setup        - Configure ~/.config/rclone/rclone.conf from .env"
	@echo "  make r2-ls           - List Cloudflare R2 bucket partitions via rclone"
	@echo "  make r2-size         - Measure total object count and size on Cloudflare R2"
	@echo "  make sprint-close    - Validate the sprint handoff and print the next-conversation prompt"

install:
	cd services/go-server && go mod download
	cd apps/web && (npm ci || npm install)
	git config core.hooksPath .githooks
	chmod +x .githooks/* || true

setup-hooks:
	git config core.hooksPath .githooks
	chmod +x .githooks/* || true

dev-go:
	cd services/go-server && go run ./cmd/server

build-go:
	cd services/go-server && go build -o bin/server ./cmd/server && go build ./...

test-go:
	cd services/go-server && go test ./... -race

test-model:
	cd services/cv-engine && python3 -m unittest discover -s . -p "test_*.py"

dev-cv:
	cd services/cv-engine && CV_PORT=8000 PORT=8000 python3 server.py

dev-model:
	docker compose -f docker-compose.local.yml up -d

lint-go:
	cd services/go-server && golangci-lint run

swagger:
	cd services/go-server && (which swag > /dev/null 2>&1 && swag init -g internal/httpserver/server.go -o docs || $$(go env GOPATH)/bin/swag init -g internal/httpserver/server.go -o docs || $(HOME)/go/bin/swag init -g internal/httpserver/server.go -o docs)

dev-web:
	cd apps/web && npm run dev -- -p 3001

dev-all:
	@echo "========================================================"
	@echo " Starting all Camera View services..."
	@echo " - Go Backend API:       http://localhost:3000"
	@echo " - Next.js Frontend Dev: http://localhost:3001"
	@echo " (Press Ctrl+C to stop all services)"
	@echo "========================================================"
	@trap 'kill 0' SIGINT SIGTERM EXIT; (cd services/go-server && go run ./cmd/server) & (cd apps/web && npm run dev -- -p 3001) & wait

crawl:
	node tools/crawler/get_all_cameras.js

geo-enrich:
	python3 tools/geo-enrich/enrich.py --cameras cameras_all.json --boundaries tools/geo-enrich/data/phuong_boundaries.geojson --output cameras_enriched.json

normalize-roads:
	python3 tools/geo-enrich/normalize_roads.py --input cameras_enriched.json --output cameras_enriched.json

curate-hotset:
	python3 tools/geo-enrich/curate_hotset_cameras.py --input cameras_enriched.json --output tools/geo-enrich/data/curated_hotset_cameras.json --summary

hex-polygons:
	python3 tools/geo-enrich/generate_hex_polygons.py --cameras cameras_enriched.json --output h3_hex_polygons.json

test-enrich:
	python3 -m unittest discover -s tools/geo-enrich -p "test_*.py"

docs-lint:
	python3 tools/docs/docs_lint.py

test-docs:
	python3 -m unittest discover -s tools/docs -p "*_test.py"

evidence-lint:
	python3 tools/ci/check_evidence_integrity.py --verify-all

test-ci:
	python3 -m unittest discover -s tools/ci -p "*_test.py"

test-eval:
	python3 -m unittest discover -s tools/eval -p "*_test.py"

test-harvester:
	python3 -m unittest discover -s tools/harvester -p "*_test.py"

train-detect:
	$(DET_PYTHON) tools/train/train_yolov8_detect.py --data $(DET_DATA) --epochs $(EPOCHS) --seed $(SEED)

export-detect:
	$(DET_PYTHON) tools/eval/export_yolo_detect.py --model $(DET_WEIGHTS) --output $(DET_ONNX) --imgsz 640 --verify

eval-detect:
	python3 tools/eval/eval_detection.py \
		--images-dir $(DET_DIR)/images/$(DET_SPLIT) \
		--labels-dir $(DET_DIR)/labels/$(DET_SPLIT) \
		--meta-dir $(DET_DIR)/meta/$(DET_SPLIT) \
		--engine-url $${CV_ENGINE_URL:-http://localhost:8000} \
		--out $(CV_EVAL_REPORT) \
		--json-out $(CV_EVAL_JSON) \
		--strict

calibrate-cameras:
	python3 tools/eval/calibrate_camera_thresholds.py \
		--labels-dir $(DET_DIR)/labels/$(DET_SPLIT) \
		--meta-dir $(DET_DIR)/meta/$(DET_SPLIT) \
		--eval-json $(CV_EVAL_JSON) \
		--out $(CAMERA_POLICY)

test-detect:
	python3 -m unittest discover -s tools/train -p "*_test.py"
	python3 -m unittest tools/eval/eval_detection_test.py tools/eval/calibrate_camera_thresholds_test.py

ingest-proofs:
	python3 tools/eval/ingest_proof_archive.py --archive-dir services/go-server/data/proofs/2026-11-03 --manifest-out docs/proofs/sprint11/proof_archive_manifest.json

lint-deploy:
	python3 tools/ci/check_deploy_manifests.py

test-deploy:
	python3 -m unittest discover -s tools/deploy -p "*test*.py"

# Drill the daily SQLite `.backup` archives: hermetic by default, live only
# when rclone can reach the bucket. EXTRA passes tool flags through, e.g.
#   make restore-drill EXTRA="--cycles 3"
restore-drill:
	python3 tools/deploy/restore_drill.py --mode $(RESTORE_DRILL_MODE) --out $(RESTORE_DRILL_OUT) --bucket $(RESTORE_DRILL_BUCKET) $(EXTRA)

benchmark-mock:
	python3 tools/eval/benchmark.py --analyzer mock

benchmark-real:
	python3 tools/eval/benchmark.py --analyzer cv-engine --output-report docs/reports/eval_report_d6_real.md --output-json tools/eval/results/eval_d6_real_openvino.json

smoke-eval:
	python3 tools/eval/verify_smoke_set.py --mock --strict

collect-frames:
	python3 tools/eval/collect_real_frames.py

dataset-progress:
	python3 tools/eval/dataset_progress.py

auto-harvest:
	python3 tools/eval/auto_harvest.py --scope hotset --weather auto

batch-auto-label:
	python3 tools/eval/batch_auto_label.py --limit 200


docker-build:
	docker build -t warded-stg:latest .

docker-run:
	docker run --rm -p 3000:3000 -v $(shell pwd)/data:/app/data warded-stg:latest

r2-setup:
	python3 tools/storage/setup_rclone.py

r2-ls:
	rclone lsd R2:warded-proofs/

r2-size:
	rclone size R2:warded-proofs/



cull-dead-cameras:
	python3 tools/eval/cull_dead_cameras.py --dry-run

test-cull-cameras:
	python3 -m unittest tools/eval/test_cull_dead_cameras.py

sprint-close:
	@tools/sprint/close.sh $(if $(S),--sprint $(S),) $(if $(LAUNCH),--launch,)
