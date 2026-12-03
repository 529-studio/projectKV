# Lesson #608 (P0): Perception Honesty Guard — Untrained Seg Gate, Zero-Detection UNKNOWN, and Feature-Flagged Retraction

## Context
Issue #608 identified three immediate safety/honesty hazards in the live CV pipeline before full P1–P5 slimming:
1. `select_model_xml()` and `resolve_onnx_model_path()` preferred `yolov8n_seg.xml` / `yolov8n_seg*.onnx` unconditionally, even when the segmentation head was `reinitialised_untrained`.
2. `_process_predict()` defaulted `traffic_severity = "CLEAR"` with `confidence = 0.88` whenever `vehicles == 0`, turning blind/night/empty-detection frames into false `CLEAR` verdicts.
3. Unvalidated monocular flood depth, hazard level, and short-horizon congestion forecast surfaces were exposed in Go and Web without feature-flag isolation.

## What Changed (Phase P0)
1. **Segmentation Head Metadata Guard (`services/cv-engine/server.py`)**: Added `is_seg_head_trained(model_dir)` requiring `metadata.yaml` with `head_status: trained` before `yolov8n_seg.xml` or `yolov8n_seg*.onnx` can be loaded; otherwise falls back to detection weights.
2. **Zero-Detection `UNKNOWN` Guard (`services/cv-engine/server.py`)**: `vehicles == 0` now returns `traffic_severity = "UNKNOWN"` and `confidence = 0.0` (when `flood_verdict == "CLEAR"`), never fabricating `CLEAR`.
3. **640px Code Default + 416px Staging Safety Override**: Set `DEFAULT_INPUT_RESOLUTION = 640` in `server.py` (keeping `HEADER_INPUT_RESOLUTIONS = (320, 416)` for anti-DoS load-shedding), while `docker-compose.stg.yml` sets `CV_INPUT_RESOLUTION=${CV_INPUT_RESOLUTION:-416}` for `desk-srv-01` (1.00 vCPU Celeron N2930).
4. **Disabled-by-Default Feature Flags**:
   - Go (`services/go-server`): `ENABLE_FORECAST=false` skips `initForecastHandler` and `/api/v1/cameras/:id/forecast` registration; `ENABLE_UNVALIDATED_FLOOD_FIELDS=false` strips CV-originated `FloodDepthCm`, `FloodHazardLevel`, and calibration metadata in `buildHotsetOnVerdict()` while preserving VLM `FloodSeverity`.
   - Web (`apps/web`): `FEATURE_FLAGS.ENABLE_FORECAST` and `FEATURE_FLAGS.ENABLE_FLOOD_DEPTH_HAZARD` default to `false`, hiding `<ForecastTimeline />` and depth/hazard badges until P4 validation passes.
