# ProjectKV CV Engine

Standalone Computer Vision inference service for CPU-only x86_64 edge hardware (Intel Celeron N2930 / Silvermont, SSE4.2, no AVX/AVX2) and ARM architectures.

## Architecture

- **Runtime**: Python 3.11 with ONNX Runtime `CPUExecutionProvider` (`onnxruntime==1.19.2`).
- **Model**: `yolov8n.onnx` bind-mounted read-only at `/app/models`; weights are never baked into the image.
- **Port**: `8000` (Internal Docker network only, `traefik.enable=false`).
- **Resource Constraints**: Cgroups limits: `512MB RAM`, `1.0 CPU`.
- **Reference**: Evaluated and benchmarked in [`docs/spike-cv-runtime.md`](../../docs/spike-cv-runtime.md) (Issue #104).

## Backends and inference concurrency

`CV_BACKEND` selects how the YOLOv8n graph executes; preprocessing, post-processing and the HTTP contract are identical on both paths.

- `ort` (image default): ONNX Runtime. This image installs the CPU wheel only, so the session resolves `CPUExecutionProvider`. `CV_REQUIRE_CUDA=0` is the documented deployment contract; setting it to `1` keeps the fail-closed GPU behaviour for hosts that do install `onnxruntime-gpu`.
- `openvino`: supported by `server.py` but not installed in this image. Selecting it on the slim image leaves the engine in standby and `/healthz` still answers 200 with `openvino_available: false`.

When the session resolves `CUDAExecutionProvider`, forward passes are serialized inside the process (`ORTModel._run_lock`): concurrent `session.run` calls on the CUDA provider abort the process with `CUDA failure 700`. That path is unused on the CPU deployment.

## Endpoints

- `GET /healthz`, `GET /health`: Health check endpoints; both return HTTP 200 without OpenVINO installed.
- `GET /info`: Runtime engine and device information.
- `POST /predict`: Accepts raw JPEG snapshot image bytes and returns vehicle counts, confidence, and traffic severity.

## Local Build & Run

```bash
# Place yolov8n.onnx under ./models first
docker build -t projectkv-model -f services/cv-engine/Dockerfile .
docker run --rm -p 8000:8000 -v "$PWD/models:/app/models:ro" --memory=512m --cpus=1.0 projectkv-model
```

## Secondary Edge INT8 Deployment (CPU Nodes)

Secondary edge nodes run statically quantized INT8 ONNX weights (`yolov8n_640_int8.onnx`) via `CPUExecutionProvider` using `docker-compose.cv-edge.yml`:

```bash
# Verify artifact integrity (Rule 10 size > 1MB & Shannon entropy >= 3.0) and emit manifest
python3 tools/cv/deploy_edge_int8.py --model models/yolov8n_640_int8.onnx --smoke-test

# Launch secondary CPU edge worker
docker compose -f docker-compose.cv-edge.yml up -d
```
