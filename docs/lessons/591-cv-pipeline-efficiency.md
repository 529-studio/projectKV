# Lesson 591: CPU-Capped ORT Thread Oversubscription and Overloaded 503 Semantics

## Navigation Aid & Quick Reference

- **Domain**: CV inference efficiency, ONNX Runtime thread governance, Go-to-Python error semantics.
- **Relevant Issues**: Issue #591 (3h live baseline on `desk-srv-01`), Issue #587 (CPU slim migration).
- **Key Files**:
  - `services/cv-engine/server.py` (`resolve_ort_thread_counts`, `open_ort_session`, `box_polygon_anchor`, `GET /metrics`)
  - `services/go-server/internal/cvclient/cvengine.go` (`EngineShedError`, pre-inference SHA-256 frame dedup, `isRetryableTransportError`)
  - `services/go-server/internal/hotset/scheduler.go` (`SetDispatchDelay`)
  - `docker-compose.stg.yml` (`HOTSET_MAX_PARALLEL`, `ORT_NUM_THREADS`, `CV_INFERENCE_CONCURRENCY`)

---

## 1. Context & Problem Statement

After PR #588 moved `warded-model` onto `desk-srv-01` (Intel Celeron N2930, 1.00 vCPU cap, FP32 ONNX Runtime), a 3-hour live baseline (`2026-11-29T17:07:29Z` to `20:07:30Z`, 1,331 responses at ~111 req/min / 1.85 rps) recorded:

- **3.23% inference shedding** (18 HTTP `429` + 25 HTTP `503` timeouts), **`99.26%` CPU** usage on `warded-model`, and CPU PSI `some avg300 = 87.91` while host CPU remained `62.9%` idle.
- **329 of 411 client-visible errors mislabeled** as `"cv-engine standby: no model loaded (HTTP 503 ...)"` even though `RestartCount=0` and a model was loaded the entire time.
- **21 `context deadline exceeded after 4 attempt(s)` retries** amplifying queue saturation.

## 2. Root Causes

1. **Demand > Single-Core FP32 Capacity**: Single-stream FP32 inference on Celeron N2930 takes `p50 = 704 ms` (~1.42 rps ceiling), while `warded-backend` sent `1.85 rps` (57 fixed cameras / 30s) in `maxParallel=10` bursts, including identical static snapshots (`FrozenDetector` ran *after* inference in `jobs.go`).
2. **Silent ORT Thread Oversubscription**: `open_ort_session()` created `ort.InferenceSession` without `ort.SessionOptions()`, ignoring `ORT_NUM_THREADS`. On a 4-core host capped to 1.00 vCPU, `4` concurrent slots x `4` default intra-op threads spawned up to `16` runnable threads thrashing on CFS quota.
3. **Overloaded HTTP `503`**: Both `acquire_slot(timeout=5.0)` and `standby_dummy` returned `503`, and Go `cvengine.go` mapped any `503` unconditionally to `"no model loaded"`.
4. **Letterbox-to-Polygon Coordinate Skew**: `box_polygon_anchor()` divided letterboxed coordinates by `(actual_w, actual_h)` without subtracting `(pad_x, pad_y)` before testing normalized `[0, 1]` roadway polygons.

## 3. Resolution

- **ORT Thread Governance (`server.py`)**: Added `resolve_ort_thread_counts()` (default `1, 1`) and `ort.SessionOptions()` (`ORT_SEQUENTIAL`) in `open_ort_session()`.
- **Explicit Reject Reason (`server.py` & `cvengine.go`)**: Added `X-CV-Reject-Reason` header and JSON `reason` (`queue_timeout` vs `no_model`), decoded in Go into typed `EngineShedError` so load sheds never log as `"no model loaded"`.
- **Pre-Inference Dedup & Smoothed Pacing (`cvengine.go`, `scheduler.go`, `main.go`)**: Added a SHA-256 gate before `POST /predict` that reuses the previous verdict for byte-identical snapshots, capped at 10 skipped cycles (`WithFrameDedup`, on by default) before a heartbeat inference. `FrozenDetector` is unaffected because it hashes the `proxyCache` bytes in `jobs.go`, not the inference result. Two properties must be kept in mind:
  - **Engine-side state does not advance on a skipped frame.** `hazard_classifier.HazardLatch` confirms a de-escalation only after two consecutive agreeing observations, so an exactly repeated frame *is* the confirmation frame; dedup therefore delays publication of a flood-level drop until the heartbeat, up to `10 x HOTSET_INTERVAL_SECONDS` = 300 s at 30 s. The direction is conservative, and the 180 s latch TTL makes the heartbeat a fresh first observation, so the delay is bounded rather than permanent.
  - **Byte equality is rarer than "static frame" suggests.** The upstream DOT OSD clock and JPEG re-encoding change the hash every second (Issue #593), so the gate's value must be measured, not assumed: `warded_cv_frame_dedup_skips_total` and the first-skip log line (`[CV] pre-inference dedup engaged`) are the evidence. A zero counter over a sustained soak means the gate is inert.
  - Retrying `net.Error` timeouts was also removed so a saturated worker is not hit 4x per cycle, and ONNX dispatches are spaced 250 ms apart (`HOTSET_MAX_PARALLEL=2` in `docker-compose.stg.yml`).
- **Observability & Skew Fix (`server.py`)**: Exposed `GET /metrics` from `queue_manager.stats()`, logged `latency_ms` + `queue_depth` on `/predict`, and unpadded `box_polygon_anchor()` using `pad_x, pad_y`.
