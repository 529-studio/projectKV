# Detection Dataset v1 (Issue #608 P4)

The serving contract is one ONNX Runtime CPU runtime, one YOLOv8n **detect** graph
at 640 px, and one taxonomy: `motorcycle`, `car`, `bus`, `truck`. The engine
returns traffic severity, per-class counts, confidence and quality flags, or
`UNKNOWN` when the frame cannot be measured. Segmentation, monocular depth,
hazard levels, directional capacity/PCU and forecast are retired by Issue #608.

This document is the executable specification for the P4 dataset, training,
gate and deployment allowlist. `tools/eval/eval_detection.py` and
`tools/eval/calibrate_camera_thresholds.py` implement the gate described here.

## 1. Layout

```
data/detect/
├── dataset.yaml                # path/train/val/names for ultralytics
├── images/
│   ├── train/<stem>.jpg
│   └── val/<stem>.jpg
├── labels/
│   ├── train/<stem>.txt        # "<cls> <cx> <cy> <w> <h>" normalised to [0, 1]
│   └── val/<stem>.txt
└── meta/
    ├── train/<stem>.json       # {"camera_id": "...", "traffic": "CLEAR", "captured_at": "..."}
    └── val/<stem>.json
```

`<stem>` is globally unique (`<camera_id>_<unix_ts>`). `dataset.yaml` declares
exactly the four canonical class names in that order. A file with no boxes is
legal and means "no vehicle in frame"; a frame that is blind, blacked out or
blurred is **not** part of the dataset — it is rejected by the engine at
inference time and would poison the confusion matrix.

`meta/*.json` is the severity ground truth. `traffic` must be one of `CLEAR`,
`MODERATE`, `HEAVY`, `CONGESTED`. There is no `UNKNOWN` ground truth: an
unlabelled frame is simply absent.

## 2. Collection targets

| Dimension | Target |
|---|---|
| Frames | 1,500–2,000 labelled frames |
| Cameras | 12–15 Hot Set cameras, spread across the priority corridors |
| Stratification | day, night, rain; peak and off-peak |
| Severity | every camera must hold all four bands before it can be admitted |

Frames come from the proof archive and the harvester
(`make auto-harvest`, `make collect-frames`). Frames produced by a model
checkpoint that has not been evaluated are pre-labels only and are excluded from
the gate split until a human confirms them.

## 3. Labelling rules

* Draw one box per vehicle; the four classes are `motorcycle`, `car`, `bus`,
  `truck`. A van is `car`; a container lorry is `truck`.
* Boxes must enclose visible vehicle bodywork, not just the windshield.
* Partially occluded vehicles are labelled when a driver could identify them;
  otherwise they are skipped.
* Rain droplets, glare and motion blur do not change a label — if the frame is
  unreadable, discard the frame.
* Severity is the scene-wide worst queue state, judged from the queue a driver
  would meet, not from the count of labelled boxes.

## 4. Splits

Split by `(camera_id, date)`, never per frame:

* one camera's frames never appear in both `train` and `val` for the same day,
* every camera in `val` must also be present in `train` on another day,
* a camera that appears only in `val` is reported as unseen, not scored as a
  regression.

Per-camera scores are what the allowlist consumes, so a split that cannot report
per-camera support fails `eval_detection.py` as `INCOMPLETE`.

## 5. Training

```bash
make train-detect                 # EPOCHS=150, imgsz=640, seed=42 by default
make export-detect DET_WEIGHTS=runs/detect/train/weights/best.pt
```

* `tools/train/train_yolov8_detect.py` refuses a segmentation class list, a
  non-640 image size and a `-seg` checkpoint.
* `tools/eval/export_yolo_detect.py` refuses a non-detect task, a graph whose
  input is not `[1, 3, 640, 640]`, an output that is not `[1, 84, N]`, an opset
  below 12, or a file under 1 MB.

## 6. Gate

`make eval-detect` scores the live engine (severity and ECE) or a precomputed
prediction file (severity, ECE and per-class AP50). The gate is strict:

| Metric | Threshold |
|---|---|
| `motorcycle` AP50 | >= 0.65 |
| `car` AP50 | >= 0.65 |
| `bus` AP50 | >= 0.50 |
| `truck` AP50 | >= 0.50 |
| Severity macro F1 | >= 0.60 |
| CONGESTED recall | >= 0.60 |
| ECE | <= 0.10 |

The verdict is `FAIL` on any miss, `INCOMPLETE` when a class or severity band has
no ground-truth support, and `PASS` only when both are empty. `--strict` exits
non-zero unless the verdict is `PASS`, so CI cannot promote an unsupported model.

Artifacts: `docs/reports/cv_detection_eval.md` and
`docs/reports/cv_detection_eval.json`. The live engine reports counts but no
boxes, so AP50 is marked *not measured* rather than estimated.

## 7. Allowlist and thresholds

```bash
make calibrate-cameras
```

`tools/eval/calibrate_camera_thresholds.py` fills three ascending count cutoffs
(`moderate`, `heavy`, `congested`) by grid search over the observed counts and
admits a camera only when:

* it has at least 40 labelled frames,
* all four severity bands appear in its labels,
* its own macro F1 clears 0.60,
* and the split report (when supplied) is `PASS`.

The output is `configs/cv_camera_policy.yaml`. The body is **JSON** — valid YAML
— because the stdlib-only cv-engine image must not gain a YAML dependency. It
carries `global_thresholds`, `allowlist`, and a per-camera entry with
`enabled`, `thresholds` and `reasons`.

The engine reads it through `CV_CAMERA_POLICY`. When the variable is set:

* a camera outside the allowlist returns `200` with `status="unlisted"`,
  `traffic_severity="UNKNOWN"` and `X-CV-Reject-Reason: camera_not_in_policy`,
* an admitted camera uses its calibrated cutoffs,
* an empty or unreadable policy is logged and ignored rather than silently
  rejecting every camera.

Leaving `CV_CAMERA_POLICY` unset keeps the previous behaviour (global cutoffs for
every camera) so a staging deploy is not blacked out by a missing file. The
committed `configs/cv_camera_policy.yaml` has an empty allowlist until the P4
gate passes on real frames.

## 8. Honesty rules

* No synthetic frames, mock models or template labels in release evidence.
* Zero detections, blackout, fog and rejected blur return `UNKNOWN`, never
  `CLEAR`.
* No endpoint and no tool may emit `saturation_index`, `pcu_total`, `directions`,
  `flood_depth_cm`, `flood_hazard_level` or a forecast from this pipeline.
* `UNKNOWN` is a valid, expected outcome; a camera admitted by a thin dataset is
  worse than a camera that reports `UNKNOWN`.

## 9. Status

P0–P3 and the P5 tooling retirement are in place. P4 remains open until the
1,500–2,000 frames are captured and labelled; the gate report is the evidence
that closes it.
