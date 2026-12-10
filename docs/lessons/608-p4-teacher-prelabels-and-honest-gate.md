# 608 — Teacher pre-labels can exercise a detection pipeline but never sign its gate

## Context

Issue #608 P4 replaces the stock COCO YOLOv8n with one 640 px detector over a
four-class Vietnamese taxonomy (motorcycle, car, bus, truck) plus per-camera severity
thresholds. The gate is a set of metric targets: motorcycle/car AP50 >= 0.65,
bus/truck >= 0.50, severity macro F1 >= 0.60, CONGESTED recall >= 0.60, ECE <= 0.10.

No human box annotations existed in the repository or in R2. The only labels available
were frame-level severity labels produced by the stock detector's own count thresholds
(`labels.traffic` in the harvester sidecar). Annotating 1,680 frames by hand was not
possible in the session, and pretending otherwise would have produced exactly the
artefact the issue was opened to remove.

## Decision

Build the entire pipeline against COCO-640 teacher pre-labels, keep the provenance of
every label file, and force the gate to `BLOCKED` while validation labels are not
`human:*`.

Concretely:

- `tools/eval/prelabel_detection.py` writes `label_source: teacher:coco_yolov8n_640`
  into `labels_provenance.json` and refuses to overwrite a `human:*` file.
- `tools/eval/import_detection_labels.py` requires `--confirm-reviewed` and replaces
  the provenance with `human:<reviewer>`. There is no flag that fabricates a reviewer.
- `evaluate_gate()` has two independent conditions: the metric targets and the label
  provenance. Teacher labels produce `BLOCKED`, never `PASS` and never `FAIL`, because
  the numbers are not admissible evidence either way.
- Splits are grouped by `(camera_id, local_date)`, so a held-out frame can never be
  explained by its neighbour from the same ten-minute window.
- The default gate report pairs the permissive slice with the served slice. With a
  loaded policy, a camera outside the allowlist answers `UNKNOWN`, and scoring only the
  frames it answered would drop 137 of 179 labelled val frames — the served slice is
  what the deployment would actually do.

## Consequences

The published numbers are honest and they are not a pass:

- Detection against teacher boxes is strong (val AP50: motorcycle 0.773, car 0.883,
  bus 0.613, truck 0.595) but circular, so it says nothing about accuracy on a human
  definition of a motorcycle.
- Severity macro F1 is 0.138 on the served slice and 0.381 permissive. Both miss the
  0.60 target, and the policy allowlists only 5 of 14 cameras on the training split.
- CONGESTED support is 0 on both splits, so the recall target is reported unmet rather
  than silently satisfied by an absent class.
- `configs/cv_camera_policy.yaml` ships empty. Enabling it with no calibrated camera
  would black out every camera with `UNKNOWN`; the calibration output lives in the
  gitignored dataset directory as `candidate_policy.yaml` until a human-reviewed
  evaluation reads `PASS`.

The reusable lesson: keep the honesty guard in the measurement function, not in the
person running it. A gate that can only be signed by a human-reviewed dataset does not
depend on remembering to be honest on a bad day.
