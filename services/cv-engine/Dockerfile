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

# One file, one runtime. The engine has no hazard/calibration imports, so there is
# nothing else to copy and no module that can fail at container start.
COPY services/cv-engine/server.py /app/

# Model weights are bind-mounted at /app/models (see docker-compose.stg.yml), never
# baked into the image. The 640 default is the serving contract; an operator can
# restart with CV_INPUT_RESOLUTION=320/416 for a capacity-constrained host.
ENV PORT=8000 \
    MODEL_DIR=/app/models \
    CV_ONNX_MODEL=/app/models/yolov8n.onnx \
    CV_INPUT_RESOLUTION=640 \
    PYTHONUNBUFFERED=1

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
  CMD wget --no-verbose --tries=1 --spider http://localhost:8000/healthz || exit 1

ENTRYPOINT ["python3", "/app/server.py"]
