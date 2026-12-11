# ProjectKV CV Engine

Single-service Computer Vision inference for CPU-only x86_64 edge hardware (Intel Celeron N2930 / Silvermont, SSE4.2, no AVX/AVX2).

## Architecture

- **Runtime**: Python 3.11 with ONNX Runtime `CPUExecutionProvider` (`onnxruntime==1.19.2`). There is no OpenVINO, CUDA or INT8 path.
- **Model**: one YOLOv8n detect graph bind-mounted read-only at `/app/models`; weights are never baked into the image. The default resolution is 640 px.
- **Port**: `8000` (internal Docker network only, `traefik.enable=false`).
- **Reference**: Evaluated in [`docs/spike-cv-runtime.md`](../../docs/spike-cv-runtime.md) (Issue #104); slimmed to this contract in Issue #608 P1.

## Serving contract (`POST /predict` v2)

```json
{
  "schema_version": 2,
  "status": "ok",
  "model": "yolov8n_640",
  "input_resolution": [640, 640],
  "latency_ms": 12.3,
  "traffic_severity": "CLEAR",
  "confidence": 0.72,
  "vehicles_detected": 14,
  "vehicle_counts": {"motorcycle": 10, "car": 3, "bus": 0, "truck": 1},
  "quality": {"night": false, "rain": null, "blur": 0.12, "detector_coverage": 0.81}
}
```

- `traffic_severity` is one of `CLEAR`, `MODERATE`, `HEAVY`, `CONGESTED`, `UNKNOWN`. Zero detections always return `UNKNOWN` with confidence `0.0`.
- `quality.rain` is `null`: a single RGB frame carries no reliable rain measurement. `quality.blur` is a relative flatness score (0 sharp, 1 flat); frames at/above `CV_BLUR_REJECT_THRESHOLD` (default 0.95, day only) return `status="degraded"` and `UNKNOWN`.
- No flood, depth, hazard, directional or forecast field is produced by this service.
- `HTTP 503` + `source="standby_dummy"` means no model is loaded. `HTTP 429`/`503` + `X-CV-Reject-Reason` means load shedding or stale frame.

## Environment

| Variable | Default | Meaning |
|---|---|---|
| `CV_ONNX_MODEL` | `$MODEL_DIR/yolov8n.onnx` | Explicit graph path; missing means standby. |
| `CV_INPUT_RESOLUTION` | `640` | 320/416/640 operator override; a per-request `X-Target-Resolution` may select 320/416 only. |
| `ORT_NUM_THREADS` | `1` | Intra-op threads. |
| `CV_INFERENCE_CONCURRENCY` | `4` | Concurrent inference slots. |
| `CV_QUEUE_MAX` | `10` | Backpressure threshold. |
| `CV_BLUR_REJECT_THRESHOLD` | `0.95` | Flat-frame rejection score. |
| `CV_CAMERA_POLICY` | *(unset)* | Reviewed per-camera policy YAML (`configs/cv_camera_policy.yaml`). When set, an unlisted camera returns `status="degraded"`, `reason="camera_not_in_allowlist"` and `UNKNOWN`; a configured but unparseable policy fails closed for every camera. |

A static graph always executes and reports its baked shape; the resolution header cannot change what a static IR runs.

## Local Build & Run

```bash
# Place yolov8n.onnx under ./models first
docker build -t projectkv-model -f services/cv-engine/Dockerfile .
docker run --rm -p 8000:8000 -v "$PWD/models:/app/models:ro" --memory=512m --cpus=1.0 projectkv-model
```
