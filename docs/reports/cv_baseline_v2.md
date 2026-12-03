# AI Analyzer Evaluation Report (ADR-004 §D6 Accuracy Gate)

- **Generated At**: `2026-12-03T06:28:15.265476+00:00`
- **Analyzer**: `cv-engine` (`yolov8n_ort_640`)
- **Evaluation Dataset**: `200` labeled frames from `/tmp/labels_200_p0.json`

## 1. Executive Summary & Accuracy Gate

| Gate Metric | Target | Actual Value | Verdict |
|---|---|---|---|
| **Flood False-Negative Rate (FNR)** | ≤ 5.0% | **0.0%** (0/0 missed) | **INCOMPLETE** (0 flood frames evaluated; passive accumulation window active) |
| Traffic Macro F1 | ≥ 0.70 | **0.798** | **[INCOMPLETE]** (0 support: HEAVY, CONGESTED; macro covers 2 of 4 classes) |
| Flood Macro F1 | ≥ 0.80 | **0.115** | **[FAIL]** (Below 0.80 Target) |

> **Traffic gate note**: `compute_summary_f1` averages only classes with support. HEAVY and CONGESTED have 0 labeled frames in this run, so the 0.798 macro is a two-class figure and cannot satisfy the four-class gate (the missing classes would contribute 0.0 F1). Treat the traffic gate as **INCOMPLETE** until the composition targets in §2 are met.

> **Safety Gate Rule (ADR-004 §D6)**: A flood false-negative (failing to detect standing water or deep floods) directs drivers into hazardous corridors. Until the flood FNR is rigorously ≤ 5.0% across ≥60 rain/flood frames, route verdicts cannot show an unrestricted 'clear' state.

## 2. Dataset Composition Progress (Target: ≥300 Frames)

| Category | Target | Current Count | Progress | Status |
|---|---|---|---|---|
| Clear/dry/day | 100 | 10 | `[=.........]` 10% | [10/100 (10%)] |
| Moderate traffic | 50 | 100 | `[==========]` 200% | [COMPLETE] |
| Heavy/congested | 50 | 0 | `[..........]` 0% | [0/50 (0%)] |
| Rain (any traffic) | 40 | 174 | `[==========]` 435% | [COMPLETE] |
| Flood shallow | 20 | 0 | `[..........]` 0% | [0/20 (0%)] |
| Flood deep | 10 | 0 | `[..........]` 0% | [0/10 (0%)] |
| Night | 30 | 0 | `[..........]` 0% | [0/30 (0%)] |

## 3. Traffic Classification Performance

| Class | Precision | Recall | F1-Score | Support |
|---|---|---|---|---|
| **CLEAR** | 0.899 | 0.890 | 0.894 | 100 |
| **MODERATE** | 0.845 | 0.600 | 0.702 | 100 |
| **HEAVY** | 0.000 | 0.000 | 0.000 | 0 |
| **CONGESTED** | 0.000 | 0.000 | 0.000 | 0 |
| *Macro Avg* | - | - | **0.798** | 200 |
| *Weighted Avg* | - | - | **0.798** | 200 |

### Traffic Confusion Matrix

| Actual \ Predicted | CLEAR | MODERATE | HEAVY | CONGESTED | Total |
|---|---|---|---|---|---|
| **CLEAR** | 89 | 11 | 0 | 0 | **100** |
| **MODERATE** | 10 | 60 | 18 | 12 | **100** |
| **HEAVY** | 0 | 0 | 0 | 0 | **0** |
| **CONGESTED** | 0 | 0 | 0 | 0 | **0** |

## 4. Flood Classification Performance

| Class | Precision | Recall | F1-Score | Support |
|---|---|---|---|---|
| **NONE** | 0.130 | 1.000 | 0.230 | 26 |
| **SHALLOW** | 0.000 | 0.000 | 0.000 | 0 |
| **DEEP** | 0.000 | 0.000 | 0.000 | 0 |
| **UNKNOWN** | 0.000 | 0.000 | 0.000 | 174 |
| *Macro Avg* | - | - | **0.115** | 200 |
| *Weighted Avg* | - | - | **0.030** | 200 |

### Flood Confusion Matrix

| Actual \ Predicted | NONE | SHALLOW | DEEP | UNKNOWN | Total |
|---|---|---|---|---|---|
| **NONE** | 26 | 0 | 0 | 0 | **26** |
| **SHALLOW** | 0 | 0 | 0 | 0 | **0** |
| **DEEP** | 0 | 0 | 0 | 0 | **0** |
| **UNKNOWN** | 174 | 0 | 0 | 0 | **174** |

## 5. Flood False-Negative Diagnostic (Missed Floods)

**Zero false-negative flood events detected in evaluated frames.**

## 6. Sliced Analysis (Weather & Lighting)

### Weather Slice

| Weather Condition | Frames | Traffic Accuracy | Flood Accuracy |
|---|---|---|---|
| **dry** | 26 | 76.9% | 100.0% |
| **rain** | 174 | 74.1% | 0.0% |

### Time of Day Slice

| Lighting / Time | Frames | Traffic Accuracy | Flood Accuracy |
|---|---|---|---|
| **dawn_dusk** | 14 | 78.6% | 100.0% |
| **day** | 186 | 74.2% | 6.5% |

## 7. Inference Latency

| Measurement | p50 | p95 | p99 | n |
|---|---|---|---|---|
| Wall (decode + letterbox + analyze) | 114.901 ms | 153.502 ms | 190.142 ms | 200 |
| Sequential `/predict` HTTP probe (`yolov8n_ort_640`, local Colima 1.00 vCPU cap) | 154.42 ms | 184.17 ms | 191.67 ms (max) | 40 |
| Interleaved `/predict`, 320 static (`yolov8n.onnx`) on `desk-srv-04` | 58.3 ms | 67.6 ms | 70.1 ms | 100 |
| Interleaved `/predict`, 640 static (`yolov8n_640.onnx`) on `desk-srv-04` | 85.7 ms | 92.3 ms | 96.3 ms | 100 |

The on-host probe ran on the CV engine container on guest `desk-srv-04` (Intel Celeron N2930
host; container limits `--cpus=4 --memory=2g`, `ORT_NUM_THREADS=4`,
`CV_INFERENCE_CONCURRENCY=1`), using the same 61 KB CCTV proof JPEG for alternating 320/640
requests (110 pairs, first 10 discarded). 640 adds ~27 ms p50 and ~25 ms p95 over 320 on this
host and remains under 100 ms p95. The earlier single-run outlier (1448 ms max) was the first
request's cold start; it is excluded from these warm percentiles.

## 8. Provenance & R2 Artifacts

- **Dataset Source**: `R2:warded-proofs/labels/2026-12-02` & `R2:warded-proofs/proofs/2026-12-02` (200 stratified frames).
- **R2 Archive**: `R2:warded-proofs/reports/issue-608/` (`cv_baseline_v2.md`, `cv_baseline_v2.json`, `cv_baseline_v2_latency.json`).
- **On-host 640 artifact**: `yolov8n_640.onnx`, 12.3 MB, SHA-256
  `b7eda33a1a165d9446a076b7852a3e5a3e21d5626ac2b96620eb71d30583765f`, exported 2026-12-03 from the
  stock Ultralytics `yolov8n.pt` (COCO, same origin as the deployed 320 graph) with Ultralytics
  `8.4.226`, `imgsz=640`, `opset=12`, `simplify=True`; stored at
  `/opt/cv/models-640/yolov8n_640.onnx` on `desk-srv-04`. It is not a new fine-tune.
- **Note**: The Colima rows were measured on Apple Silicon (`1.00 vCPU` cap). The on-host rows
  replace the former "must still be probed on-host" caveat: 640 is viable on the Celeron at
  <100 ms p95. The `CV_INPUT_RESOLUTION=416` staging override was not removed; the inference
  host container is configured manually and now runs `CV_INPUT_RESOLUTION=640`. The live
  `warded-model` container on `desk-srv-04` was switched to the 640 graph on 2026-12-03
  (container `d1bf1313…`, stopped rollback container `warded-model-pre-640`). On the 51
  archived frames, 640 detected a mean of 6.18 vehicles vs 3.04 at 320 and reduced
  zero-detection `UNKNOWN` results from 10 to 3, so the cutover changed verdicts as well as
  latency.
