# CPU-only inference image. The deployment target is the Intel Celeron N2930 edge host
# (Silvermont, SSE4.2, no AVX/AVX2); a CUDA base would pull several GB of user-space
# libraries that host cannot execute. ONNX Runtime's CPUExecutionProvider is the only
# execution path here, and the graph is the mounted `yolov8n.onnx`.
FROM python:3.11-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    wget \
    ca-certificates \
 && rm -rf /var/lib/apt/lists/*

COPY services/cv-engine/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

# `server.py` imports its sibling `hazard_classifier` at module load, so both files
# must be in the image; copying only server.py makes the container die on import.
# `calibration.json` (§2.2) ships as the committed empty template so the loader always
# finds a parseable file at its default path; operators override it with a bind mount.
COPY services/cv-engine/server.py services/cv-engine/hazard_classifier.py services/cv-engine/calibration.json /app/

# Model weights are bind-mounted at /app/models (see docker-compose.stg.yml), never
# baked into the image. CV_REQUIRE_CUDA=0 states explicitly that CPU execution is the
# intended contract, so a session resolving only CPUExecutionProvider is healthy.
ENV PORT=8000 \
    MODEL_DIR=/app/models \
    CV_BACKEND=ort \
    CV_ONNX_MODEL=/app/models/yolov8n.onnx \
    CV_REQUIRE_CUDA=0 \
    CV_INPUT_RESOLUTION=320 \
    PYTHONUNBUFFERED=1

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
  CMD wget --no-verbose --tries=1 --spider http://localhost:8000/healthz || exit 1

ENTRYPOINT ["python3", "/app/server.py"]
