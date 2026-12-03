# Lesson 608 (P1): Slim the CV engine to one honest contract

## Context

Issue #608's P0 shipped guards on top of a 2,573-line engine that still carried two
runtimes (OpenVINO default, ORT backup), a segmentation decode path, monocular depth,
physical hazard levels, directional capacity, calibration loading, INT8 selection and
CUDA recovery. Every one of those paths was reachable from `/predict`, so a removal
could not be a deletion of dead code alone: the response shape had to become the
contract first.

P1 implemented the target contract: ONNX Runtime CPU, one YOLOv8n detect graph, one
taxonomy, one response.

## What changed

- `services/cv-engine/server.py` was rewritten from 2,573 to ~1,400 lines and now
  serves exactly `schema_version: 2` with `traffic_severity`, `confidence`, counts and
  `quality {night, rain, blur, detector_coverage}`. No flood, depth, hazard,
  directional or forecast key can be emitted.
- Removed the OpenVINO loader, CUDA provider/recovery, INT8 precision selection,
  calibration loader, segmentation decode, water ratio, submersion, hazard ladder and
  directional region aggregation. `hazard_classifier.py`, its tests and
  `calibration.json` are deleted.
- The Dockerfile copies one Python file; compose files stop setting runtime/GPU knobs
  and the local mount no longer references the deleted sibling modules.
- Zero detections, blackouts and flat day frames return `UNKNOWN` with confidence
  `0.0`. Night frames are reported (`quality.night`) but not rejected as blur.
- The v2 response has no `rain` measurement: a single RGB frame cannot support one, so
  the key is `null` rather than a fabricated boolean.

## Verification

- `python3 -m unittest discover -s . -p "test_*.py"` — 43 tests pass; the suite pins
  the exact v2 key set, the forbidden-key set, NMS-before-counting, standby 503 +
  `X-CV-Reject-Reason`, shed 429, stale-frame shedding with corridor priority, static
  vs dynamic resolution, and the frame-diff cache.
- `go test ./internal/cvclient/... ./internal/hotset/...` — the rolling client still
  decodes the v2 payload; it treats the absent flood fields as `UNKNOWN` (P0 flag) and
  keeps its PCU severity until P2 trims it.
- Live staging after deployment: `/info` reports `backend=ort`,
  `input_shape=[1,3,640,640]`; `/predict` returns v2 with no forbidden keys; backend
  `/health` stays healthy.

## Lessons

1. **Remove the producer only after pinning the consumer contract.** v2 tests assert
   both required keys and the absence of every retracted key; a presence-only test
   would let the flood/hazard block return unnoticed.
2. **Do not infer tensor orientation from size alone.** YOLO exports appear as both
   `(1, 84, N)` and `(1, N, 84)`. A `dim1 > dim2` transpose heuristic silently read a
   20-anchor test tensor as anchors-first; dispatch on known channel counts first, then
   fall back to the larger-axis rule.
3. **Static graphs make load-shedding resolution a report, not a promise.** Header and
   environment resolution are resolved first, then `resolve_feed_resolution` rewrites
   the feed to the IR's baked shape; the response reports the shape actually fed.
4. **Night is not blur.** Gating a dark IR frame on Laplacian variance rejects valid
   night input. Darkness is a quality attribute; only a flat, sufficiently lit frame is
   a rejection.
5. **A boolean rain flag would be fabricated.** The single-frame engine has no rain
   evidence, so the field is explicitly `null` until a validated classifier exists.
