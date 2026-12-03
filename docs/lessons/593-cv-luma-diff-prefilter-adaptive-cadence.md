# Lesson #593: Cheap Pixel Luma-Diff Pre-Filter, Blackout Gate, ROI Masking, and Adaptive Off-Peak Cadence

## Context
SHA-256 exact-byte deduplication on the Go side (`cvclient`) misses visually static camera frames because HCMC DOT camera feeds embed a ticking timestamp OSD banner in the top ~15% of every JPEG and re-encode JPEG compression noise on every snapshot. At 700+ camera scale, forwarding every static or dark/fogged frame into YOLOv8n inference wastes CPU/GPU cycles and inflates cost per request.

## What Changed
1. **Blackout / Fog-out Gate (`services/cv-engine/server.py`)**: Downsamples incoming JPEGs to 64x64 grayscale and rejects frames with `mean_luma < FRAME_DIFF_LUMA_THRESHOLD` (default `10`) or `contrast_std < FRAME_DIFF_CONTRAST_THRESHOLD` (default `5`) before queue admission, returning a degraded `UNKNOWN` verdict with `X-CV-Reject-Reason: blackout_or_fog`.
2. **Luma-MAE Static-Scene Gate (`FrameDiffGate`)**: Excludes the top `FRAME_DIFF_OSD_CROP_RATIO` (`0.15`) OSD banner and optionally restricts comparison to `cam.Regions` polygons. If `MAE < FRAME_DIFF_MAE_THRESHOLD_PCT` (`2.0%`), skips CNN inference and serves the cached verdict (`X-CV-Cache-Hit: 1`), forcing a heartbeat inference every `FRAME_DIFF_HEARTBEAT` (`10`) skips. Priority corridor cameras bypass the skip gate.
3. **Pre-Inference ROI Masking (`apply_roi_mask`)**: When directional `regions` polygons are present, fills pixels outside the polygon union with letterbox gray `(114, 114, 114)` before `letterbox()` and model execution.
4. **Adaptive Off-Peak Cadence (`services/go-server/internal/hotset/scheduler.go`)**: Tracks consecutive `CLEAR` verdicts per non-corridor camera and linearly backs off polling from `HOTSET_INTERVAL_SECONDS` (`30s`) up to `HOTSET_CADENCE_MAX_BACKOFF_SECONDS` (`300s`) over `HOTSET_CADENCE_STEPS_TO_MAX` (`10`) steps. Resets immediately when `Registry.Touch()` is called or when a non-`CLEAR` verdict occurs.

## Key Takeaway
- **Gate ordering matters**: Header-only staleness shedding (`429`) must execute before pixel-decoding pre-filters so stale frames are dropped without paying JPEG decode cost.
- **Synthetic test fixtures**: Unit test helpers that send uniform solid-color JPEGs (`std == 0`) will trigger a contrast/fog-out gate; synthetic test frames representing real road scenes should include non-zero spatial contrast.
