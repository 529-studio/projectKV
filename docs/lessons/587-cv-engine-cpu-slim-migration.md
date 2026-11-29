# Lesson 587: A GPU-Optimized Image Is Not Portable to a Celeron Edge Host

## Navigation Aid & Quick Reference

- **Domain**: CV inference deployment, image portability, compose stack topology.
- **Relevant Issues**: Issue #587, Phase 0 benchmark in the issue body.
- **Key Files**:
  - `services/cv-engine/Dockerfile`
  - `services/cv-engine/requirements.txt`
  - `docker-compose.stg.yml` (`warded-model`)
  - `.github/workflows/docker-publish.yml`
- **Core Invariants**:
  - **The inference image must match the CPU that runs it.** A `nvidia/cuda` base adds multi-GB user space that Silvermont cannot execute, and it gives no CPU inference at all.
  - **Weights belong on the host, not in the image.** A read-only bind mount keeps the image small and makes model swaps a restart, not a rebuild.
  - **Health endpoints must not depend on an optional backend.** `server.py` imports OpenVINO lazily, so `/health` and `/healthz` answer 200 with `openvino_available: false`.
  - **One stack, one deploy.** Running the model as a Stack 14 service removes the cross-host ordering problem that Step A existed to solve.

---

## 1. Context & Problem Statement

`warded-cv-engine` ran on the desk-srv-02 GPU worker as its own Portainer stack
(`docker-compose.cv.yml`, CUDA 12.4 + OpenVINO, 2 vCPU / 2 GB). The target deployment
host desk-srv-01 is an Intel Celeron N2930 (Silvermont, SSE4.2, no AVX/AVX2, 8 GB RAM).
Pulling the CUDA image there would transfer several gigabytes for a runtime the CPU
cannot use, and the separate stack forced the CI workflow to special-case worker health.

Phase 0 confirmed the CPU path before any code changed: `onnxruntime==1.19.2`
CPUExecutionProvider on `/home/dqgiang/docker/warded-cv/models/yolov8n.onnx` exited 0
with no SIGILL, end-to-end p50 704 ms, and peak RSS 96.3 MiB under
`--cpus=1.0 --memory=512m`.

## 2. Decision

- Base the image on `python:3.11-slim` and install only `onnxruntime==1.19.2`,
  `numpy>=1.24.0`, `pillow>=10.3.0`.
- Default the container to `CV_BACKEND=ort`, `CV_ONNX_MODEL=/app/models/yolov8n.onnx`,
  `CV_REQUIRE_CUDA=0`, `CV_INPUT_RESOLUTION=320`.
- Mount `${MODEL_HOST_DIR}` read-only at `/app/models` and remove the
  `warded-model-weights` named volume.
- Drop the `model-local` profile so `warded-model` starts with Stack 14.
- Delete the desk-srv-02 deploy step and extend Stack 14 health verification to require
  `warded-backend`, `warded-frontend` and `warded-model` all running and not unhealthy.

## 3. Consequences

- A model-only change now rebuilds the image and redeploys the same stack that hosts the
  backend and frontend; `MODEL_IMAGE_TAG` is advanced only when the model build succeeds.
- `CV_ENGINE_URL` in the Stack 14 environment must point at `http://warded-model:8000`.
  It remains stack configuration, not a repository value.
- The OpenVINO code path stays in `server.py` for hosts that install the package, but this
  image never ships it; selecting `CV_BACKEND=openvino` leaves the engine in standby.
